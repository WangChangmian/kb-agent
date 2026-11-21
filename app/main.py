from collections import OrderedDict
from contextlib import contextmanager
import json
import logging
from pathlib import Path, PureWindowsPath
from threading import Lock
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints

from services.agent import AgentSession
from services.retriever import RetrievalError, retrieve, stream_from_documents

app = FastAPI()
app.mount("/static", StaticFiles(directory=Path(__file__).resolve().parent / "static"), name="static")
logger = logging.getLogger("uvicorn.error")

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
SessionId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class ChatRequest(BaseModel):
    question: Question


def _event(**fields):
    return f"data: {json.dumps(fields, ensure_ascii=False)}\n\n"


@app.post("/chat/stream")
async def chat_stream(req: ChatRequest):
    request_id = uuid4().hex

    async def generate():
        try:
            docs = await run_in_threadpool(retrieve, req.question)
            async for text in stream_from_documents(req.question, docs):
                yield _event(type="token", content=text)
            sources = [{
                "source": PureWindowsPath(doc.metadata.get("source") or "未知来源").name,
                "section": doc.metadata.get("section"),
                "content": doc.page_content[:100],
                "score": round(doc.metadata["rerank_score"], 4),
            } for doc in docs]
            yield _event(type="sources", sources=sources)
        except RetrievalError:
            logger.warning("chat_stream request_id=%s status=retrieval_error", request_id)
            yield _event(type="error", code="retrieval_error", content="知识库暂时不可用，请稍后重试。")
        except Exception as exc:
            logger.warning("chat_stream request_id=%s status=generation_error kind=%s",
                           request_id, type(exc).__name__)
            yield _event(type="error", code="generation_error", content="回答生成中断，请稍后重试。")

    return StreamingResponse(
        generate(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Request-ID": request_id},
    )


@app.get("/health")
def health():
    return {"status": "ok"}


class AgentRequest(ChatRequest):
    session_id: SessionId | None = None
    include_trace: bool = False


class SessionStore:
    """保留最近访问的会话，正在处理或排队的会话不能被淘汰。"""

    def __init__(self, capacity: int = 128):
        self.capacity = capacity
        self.sessions: OrderedDict[str, AgentSession] = OrderedDict()
        self.active: dict[str, int] = {}
        self.lock = Lock()

    @contextmanager
    def use(self, session_id: str):
        with self.lock:
            session = self.sessions.get(session_id)
            if session is None:
                if len(self.sessions) >= self.capacity:
                    idle = next((key for key in self.sessions if key not in self.active), None)
                    if idle is None:
                        raise HTTPException(status_code=503, detail="当前会话较多，请稍后重试。")
                    del self.sessions[idle]
                session = AgentSession()
                self.sessions[session_id] = session
            self.sessions.move_to_end(session_id)
            self.active[session_id] = self.active.get(session_id, 0) + 1
        try:
            yield session
        finally:
            with self.lock:
                self.active[session_id] -= 1
                if not self.active[session_id]:
                    del self.active[session_id]


_agent_sessions = SessionStore()


@app.post("/agent/chat")
def agent_chat(req: AgentRequest, response: Response):
    request_id = uuid4().hex
    session_id = req.session_id or uuid4().hex
    started = perf_counter()
    with _agent_sessions.use(session_id) as session:
        result = session.run(req.question)

    duration_ms = round((perf_counter() - started) * 1000, 2)
    logger.info(
        "agent_turn request_id=%s status=%s steps=%d duration_ms=%.2f tools=%s",
        request_id, result.status, result.steps, duration_ms,
        ",".join(f"{call.name}:{call.status}:{call.duration_ms}ms" for call in result.tools),
    )
    response.headers["X-Request-ID"] = request_id
    if result.status == "model_error":
        response.status_code = 502
    elif any(call.status == "unavailable" for call in result.tools):
        response.status_code = 503
    body = {"answer": result.answer, "session_id": session_id, "request_id": request_id,
            "status": result.status}
    if req.include_trace:
        body["trace"] = {"steps": result.steps, "duration_ms": duration_ms, "tools": result.tools}
    return body


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
