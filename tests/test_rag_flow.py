import asyncio
from unittest.mock import Mock
import json

import httpx
from langchain_core.documents import Document
from langchain_core.embeddings import DeterministicFakeEmbedding
import pytest

from app import main
from eval import run_eval
from services import ingest, retriever, vector_store


def test_ingest_retrieve_and_preserve_score_precision(tmp_path, monkeypatch):
    doc = tmp_path / "handbook.md"
    doc.write_text("## 年假制度\n\n每年有 5 天年假。", encoding="utf-8")
    monkeypatch.setattr(vector_store.settings, "vector_backend", "chroma")
    monkeypatch.setattr(vector_store.settings, "vector_db_dir", str(tmp_path / "vectors"))
    monkeypatch.setattr(vector_store, "get_embeddings", lambda: DeterministicFakeEmbedding(size=16))
    monkeypatch.setattr(retriever.settings, "retriever_score_threshold", -1.0)
    monkeypatch.setattr(retriever.settings, "rerank_score_threshold", 0.1)
    assert ingest.ingest(str(doc)) == 1

    response = {"results": [{"index": 0, "relevance_score": 0.09999}]}

    def rerank(url, *, json, headers, timeout):
        assert json["top_n"] == 1
        mocked_response = Mock()
        mocked_response.raise_for_status.return_value = None
        mocked_response.json.return_value = response
        return mocked_response

    monkeypatch.setattr(retriever.requests, "post", rerank)
    assert retriever.retrieve("年假有几天？") == []
    response["results"][0]["relevance_score"] = 0.10001
    assert retriever.retrieve("年假有几天？")[0].metadata["section"] == "年假制度"
    response["results"][0]["index"] = -1
    with pytest.raises(retriever.RetrievalError):
        retriever.retrieve("年假有几天？")


@pytest.mark.parametrize("unavailable", [True, False])
def test_sse_distinguishes_retrieval_failure_from_empty_evidence(monkeypatch, unavailable):
    def retrieve(question):
        if unavailable:
            raise retriever.RetrievalError("provider details")
        return []

    def unexpected_model():
        pytest.fail("没有证据时不应构造模型")

    monkeypatch.setattr(main, "retrieve", retrieve)
    monkeypatch.setattr(retriever, "get_llm", unexpected_model)

    async def send():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://test") as client:
            return await client.post("/chat/stream", json={"question": "员工餐厅在哪？"})

    response = asyncio.run(send())
    assert response.status_code == 200
    assert response.headers["X-Request-ID"]
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    if unavailable:
        assert [event["type"] for event in events] == ["error"]
        assert events[0]["code"] == "retrieval_error"
        assert "provider details" not in response.text
    else:
        assert events == [{"type": "token", "content": retriever.NO_EVIDENCE},
                          {"type": "sources", "sources": []}]


def test_rag_eval_uses_same_evidence_for_scoring_and_answer(monkeypatch):
    documents = [Document(page_content="每年有 5 天年假。", metadata={"section": "年假制度"})]
    calls = []

    def retrieve(question, k):
        calls.append((question, k))
        return documents

    def generate(question, docs):
        assert docs is documents
        return "15 天"

    monkeypatch.setattr(run_eval, "retrieve", retrieve)
    monkeypatch.setattr(run_eval, "answer_from_documents", generate)
    result = run_eval._rag_case({
        "question": "年假几天？", "section": "年假制度", "answer_hint": "5 天", "not_found": False,
    }, 4)
    assert calls == [("年假几天？", 4)]
    assert result["checks"] == {"evidence_hit": True, "rule_answer_match": False}
