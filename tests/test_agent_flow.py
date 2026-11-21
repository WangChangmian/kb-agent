import asyncio

import httpx
from langchain_core.messages import AIMessage
import pytest

from app import main
from services import agent


class ScriptedModel:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.requests.append(messages)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


def leave_calls(*employee_ids):
    return AIMessage(content="", tool_calls=[
        {"name": "query_leave_balance", "args": {"employee_id": employee_id}, "id": f"call-{index}"}
        for index, employee_id in enumerate(employee_ids)
    ])


def test_tool_results_match_request_ids(monkeypatch):
    model = ScriptedModel(leave_calls("E1001", "E1002"), AIMessage(content="剩余 7 天和 5 天。"))
    monkeypatch.setattr(agent, "get_llm", lambda: model)
    result = agent.AgentSession().run("两位员工还剩几天年假？")
    assert result.status == "completed"
    assert [call.status for call in result.tools] == ["ok", "ok"]
    assert [message.tool_call_id for message in model.requests[1][-2:]] == ["call-0", "call-1"]
    assert '"remaining": 7' in model.requests[1][-2].content


def test_follow_up_keeps_employee_reference_without_old_balance(monkeypatch):
    model = ScriptedModel(
        leave_calls("E1001"), AIMessage(content="张三还有 7 天。"),
        leave_calls("E1001"), AIMessage(content="张三已休 3 天。"),
    )
    monkeypatch.setattr(agent, "get_llm", lambda: model)
    session = agent.AgentSession()
    assert session.chat("E1001 还有几天？") == "张三还有 7 天。"
    assert session.chat("他休了几天？") == "张三已休 3 天。"
    first_answer_in_history = model.requests[2][-2].content
    assert "E1001（张三）" in first_answer_in_history
    assert "7 天" not in first_answer_in_history


@pytest.mark.parametrize(
    ("responses", "options", "status"),
    [
        ((leave_calls("X", "E9999", "E1001"),), {}, "tool_failure"),
        ((leave_calls("E1001"), RuntimeError("provider failed")), {}, "model_error"),
        ((leave_calls("E1001"),), {"max_steps": 1}, "step_limit"),
        ((leave_calls("E1001", "E1002"),), {"max_tool_calls": 1}, "tool_limit"),
    ],
)
def test_failed_turn_does_not_poison_next_turn(monkeypatch, responses, options, status):
    model = ScriptedModel(*responses, AIMessage(content="可以继续。"))
    monkeypatch.setattr(agent, "get_llm", lambda: model)
    session = agent.AgentSession(**options)
    assert session.run("第一次").status == status
    assert session.chat("下一次") == "可以继续。"
    assert [message.type for message in model.requests[-1]] == ["system", "human"]


def test_http_agent_sessions_are_isolated_by_default(monkeypatch):
    model = ScriptedModel(*(AIMessage(content="收到。") for _ in range(3)))
    monkeypatch.setattr(agent, "get_llm", lambda: model)
    monkeypatch.setattr(main, "_agent_sessions", main.SessionStore())

    async def send_requests():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://test") as client:
            first = (await client.post("/agent/chat", json={"question": "第一轮"})).json()
            second = (await client.post("/agent/chat", json={"question": "另一个会话"})).json()
            follow_up = await client.post("/agent/chat", json={
                "question": "追问", "session_id": first["session_id"], "include_trace": True,
            })
            assert first["session_id"] != second["session_id"]
            assert "trace" not in first
            assert follow_up.json()["trace"]["steps"] == 1
            assert follow_up.headers["X-Request-ID"] == follow_up.json()["request_id"]
            invalid = await client.post("/agent/chat", json={"question": "   "})
            assert invalid.status_code == 422

    asyncio.run(send_requests())
    assert [len(messages) for messages in model.requests] == [2, 2, 4]
    assert model.requests[-1][1].content == "第一轮"


def test_session_store_preserves_in_flight_sessions():
    store = main.SessionStore(capacity=2)
    with store.use("in-flight") as active:
        with store.use("idle"):
            pass
        with store.use("new"):
            with pytest.raises(main.HTTPException) as exc:
                with store.use("at-capacity"):
                    pass
            assert exc.value.status_code == 503
        with store.use("in-flight") as same:
            assert same is active
        assert "idle" not in store.sessions
