"""Turns through the real compiled graph, with a scripted chat model in place of Anthropic.

test_app.py replaces the graph with a stub, so it checks the API only against the stub's copy of
what LangGraph returns. These tests run LangGraph itself: the items `astream` yields, the result
of `ainvoke`, and the state the checkpointer keeps per thread, read with `get_state` and written
with `update_state`. No LLM, database or OGC server is needed.
"""

import json
import os

import pytest

# Building the agent at import needs a key to construct the client, not to call it; no metrics
# lines from test turns.
os.environ.setdefault("ANTHROPIC_API_KEY", "test")
os.environ["METRICS_FILE"] = ""

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

from src import app as app_module
from src.llm import workflow
from src.llm.variants import DEFAULT_VARIANT, VARIANTS

THREAD = "thread-0001"
SERVER = "http://pygeoapi:80/"
# The manager ends the turn at once, so the responder answers without a search.
DONE = '{"next_action": "done", "step": null, "reasoning": "scripted"}'
ANSWER = "There is nothing to build yet."


@pytest.fixture
def client(monkeypatch):
    # Each turn calls the model twice: the manager plans, then the responder answers.
    model = GenericFakeChatModel(messages=iter([DONE, ANSWER] * 2))
    monkeypatch.setattr(workflow, "llm", model)
    monkeypatch.setattr(app_module, "compiled_graph", workflow.build_workflow(VARIANTS[DEFAULT_VARIANT]))
    monkeypatch.setattr(app_module, "API_TOKEN", "")
    return TestClient(app_module.app)


def events(response) -> list[dict]:
    return [json.loads(line[len("data: "):]) for line in response.text.splitlines() if line.startswith("data: ")]


def thread_state() -> dict:
    return app_module.compiled_graph.get_state(app_module.turn_config(THREAD)).values


def test_stream_sends_the_answer_once(client):
    sent = events(client.get("/api/stream", params={"prompt": "Buffer Muenster by 500 m.", "thread_id": THREAD}))
    assert sent[-1] == {"event": "done"}
    assert [e for e in sent if e["event"] == "error"] == []
    # The answer's token chunks, without the finished message a second time (responder.py).
    answer = [e for e in sent if e["event"] == "message" and e["metadata"]["langgraph_node"] == "responder"]
    assert "".join(e["content"] for e in answer) == ANSWER


def test_thread_keeps_the_conversation(client):
    client.get("/api/stream", params={"prompt": "first", "thread_id": THREAD})
    response = client.post("/api/chat", json={"prompt": "second", "thread_id": THREAD})
    assert response.json()["response"] == ANSWER
    assert [(m.type, m.content) for m in thread_state()["messages"]] == [
        ("human", "first"), ("ai", ANSWER), ("human", "second"), ("ai", ANSWER),
    ]


def test_graph_op_edits_the_thread(client):
    client.get("/api/stream", params={"prompt": "first", "thread_id": THREAD})
    response = client.post("/api/graph/op", json={
        "thread_id": THREAD, "op": "add_node", "args": {"process_id": "buffer", "server_url": SERVER, "node_id": "a"},
    })
    assert response.status_code == 200
    state = thread_state()
    assert [n["id"] for n in state["workflow_graph"]["nodes"]] == ["a"]
    assert state["decision_history"][-1]["node"] == "manual_edit"
