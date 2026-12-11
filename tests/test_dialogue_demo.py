"""Synthetic Nemotron routing sends fixture data to the selected provider only."""

import asyncio
import json
from time import perf_counter

import httpx
import pytest

from voice import dialogue_demo as demo


@pytest.mark.parametrize("status", [200, 429, 503])
def test_nvidia_first_and_openrouter_fallback(monkeypatch, status):
    monkeypatch.setenv("NVIDIA_API_KEY", "test-nvidia")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter")
    requests = []
    direct_host = "integrate.api.nvidia.com"

    def handler(request):
        payload = json.loads(request.content)
        requests.append((request.url.host, payload))
        direct = request.url.host == direct_host
        assert request.headers["Authorization"] == f"Bearer test-{'nvidia' if direct else 'openrouter'}"
        assert payload["model"] == demo.NEMOTRON_MODEL + ("" if direct else ":free")
        assert payload["messages"][1] == {"role": "user", "content": demo.QUESTION}
        if direct and status != 200:
            return httpx.Response(status)
        if len(payload["messages"]) == 2:
            choice = {"finish_reason": "tool_calls", "message": {"tool_calls": [
                {"id": "fixture", "type": "function", "function": {
                    "name": "find_doctors", "arguments": '{"department_id":"DERM","gender":"female"}',
                }},
            ]}}
        else:
            assert json.loads(payload["messages"][-1]["content"]) == demo.DIRECTORY
            choice = {"finish_reason": "stop", "message": {
                "content": "Dr. Mira Rao is a dermatologist.", "reasoning_content": "private",
            }}
        return httpx.Response(200, json={"choices": [choice]})

    client = httpx.AsyncClient
    monkeypatch.setattr(demo.httpx, "AsyncClient",
                        lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))
    result = asyncio.run(demo.nemotron(perf_counter()))
    assert result.text == "Dr. Mira Rao is a dermatologist."
    assert result.backend == ("nvidia" if status == 200 else "openrouter")
    assert [host for host, _ in requests] == (
        [direct_host, direct_host] if status == 200 else [direct_host, "openrouter.ai", "openrouter.ai"]
    )


def test_only_fixed_clip_can_trigger_provider():
    assert demo.is_demo_question("Could you help me find a female dermatologist.")
    assert not demo.is_demo_question("Could you help me find a female dermatologist? My name is Jane.")
    assert demo.is_demo_question("Tuesday at 9:30 works for me.", demo.BOOKING[1].text)
    assert not demo.is_demo_question("No, please confirm that appointment.", demo.BOOKING[2].text)
