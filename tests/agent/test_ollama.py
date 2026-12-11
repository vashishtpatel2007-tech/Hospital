import json

import httpx
import pytest

from agent.brain import Agent
from agent.port import LocalJourney
from agent.llm import LLMConfig, LLMFailure, credential_issue, model_provider, stream_reply
from agent.ollama import OllamaClient


def chunk(content="", *, thinking="", tool=None, arguments=None, done=False, reason="stop"):
    message = {"role": "assistant", "content": content, "thinking": thinking}
    if tool:
        message["tool_calls"] = [{"function": {"name": tool, "arguments": arguments}}]
    return {"message": message, "done": done, "done_reason": reason}


def transport(requests, replies):
    def mock(request):
        assert request.url.path == "/api/chat"
        requests.append(json.loads(request.content))
        records = replies.pop(0)
        return httpx.Response(200, text="".join(json.dumps(r) + "\n" for r in records))
    return httpx.MockTransport(mock)


def test_ollama_dialogue_streams_and_uses_real_journey_tool(eng, tmp_path, monkeypatch):
    for key, value in {"AGENT_PROVIDER": "ollama", "OLLAMA_API_KEY": "synthetic-token",
                       "ANTHROPIC_API_KEY": "", "OLLAMA_MODEL": "nemotron-3-super"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AGENT_THINKING", raising=False)
    assert not credential_issue()
    requests = []
    replies = [
        [chunk(thinking="private model reasoning"), chunk(tool="list_departments", arguments={}), chunk(done=True)],
        [chunk("I can help with directions."), chunk(done=True)],
    ]
    with OllamaClient("https://ollama.com", "synthetic-token", transport=transport(requests, replies)) as client:
        agent = Agent(LocalJourney(eng),
                      phone=None, language="en", client=client, trace_dir=str(tmp_path))
        agent.start()
        reply = agent.turn("Which departments are there?")
        assert [(v.name, v.ok) for v in reply.tools] == [("list_departments", True)]
        assert "I can help with directions." in reply.text
        assert "private model reasoning" not in reply.text
    assert requests[0]["model"] == "nemotron-3-super"
    assert requests[0]["think"] is False
    assert any(t["function"]["name"] == "list_departments" for t in requests[0]["tools"])
    assert all(t["function"]["name"] != "book_appointment" for t in requests[0]["tools"])
    messages = requests[1]["messages"]
    assert sum(m["role"] == "system" for m in messages) == 1
    assert messages[-2]["tool_calls"][0]["function"]["name"] == "list_departments"
    assert messages[-1]["tool_name"] == "list_departments" and messages[-1]["role"] == "tool"
    assert json.loads(messages[-1]["content"])["ok"]


@pytest.mark.parametrize("records", [
    [chunk(tool="list_departments", arguments=None, done=True)],
    [chunk(tool="list_departments", arguments={})],
    [chunk(tool="list_departments", arguments={}, done=True, reason="length")],
])
def test_incomplete_ollama_tools_are_not_finalized(records):
    with OllamaClient("http://localhost:11434", transport=transport([], [records])) as client:
        cfg = LLMConfig(provider="ollama", model="nemotron-3-super")
        with pytest.raises(LLMFailure):
            list(stream_reply(client, cfg, system="system", tools=[], messages=[], allow_filler=False))


def test_loopback_ollama_works_without_cloud_credentials(monkeypatch):
    monkeypatch.setenv("AGENT_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    assert not credential_issue()
    assert LLMConfig().model == "nemotron-3-super"
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://unrelated.invalid")
    assert "must be" in credential_issue()


def test_ollama_key_selects_provider_without_claude(monkeypatch):
    monkeypatch.delenv("AGENT_PROVIDER", raising=False)
    monkeypatch.setenv("OLLAMA_API_KEY", "demo-token")
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    assert model_provider() == "ollama"
    assert LLMConfig().model == "nemotron-3-super"
