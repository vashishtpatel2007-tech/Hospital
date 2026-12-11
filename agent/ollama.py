"""Native Ollama chat behind the event interface used by the receptionist."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx


class OllamaError(RuntimeError):
    """A provider failure safe to include in a redacted call trace."""


def _payload(model, messages, *, system=None, tools=(), max_tokens=512, think=False, num_ctx=None, stream):
    translated = []
    state_note = None
    tool_names = {}
    for message in messages:
        role, content = message["role"], message["content"]
        if role == "system":
            state_note = content
            continue
        if isinstance(content, str):
            translated.append({"role": role, "content": content})
            continue
        if role == "assistant":
            text, thinking, calls = [], [], []
            for block in content:
                if block.type == "text":
                    text.append(block.text)
                elif block.type == "thinking":
                    thinking.append(block.thinking)
                elif block.type == "tool_use":
                    tool_names[block.id] = block.name
                    calls.append({"type": "function", "function": {"index": len(calls), "name": block.name,
                                                                      "arguments": block.input}})
            translated.append({"role": role, "content": "".join(text),
                               **({"thinking": "".join(thinking)} if thinking else {}),
                               **({"tool_calls": calls} if calls else {})})
        else:
            for block in content:
                if block.get("type") == "tool_result":
                    name = tool_names[block["tool_use_id"]]
                    translated.append({"role": "tool", "tool_name": name, "content": block["content"]})
                elif block.get("type") == "text":
                    translated.append({"role": role, "content": block["text"]})
    # Put the current workflow constraints before the history. Old snapshots can conflict with current permissions.
    system_text = "\n\n".join(part for part in (system, state_note) if isinstance(part, str) and part)
    if system_text:
        translated.insert(0, {"role": "system", "content": system_text})
    payload = {"model": model, "messages": translated, "stream": stream, "think": think,
               "options": {"num_predict": max_tokens}}
    if num_ctx is not None:
        payload["options"]["num_ctx"] = num_ctx
        payload["keep_alive"] = "30m"
    if tools:
        payload["tools"] = [{"type": "function", "function": {
            "name": t["name"], "description": t["description"], "parameters": t["input_schema"]
        }} for t in tools]
    return payload


def _block(kind, **fields):
    return SimpleNamespace(type=kind, **fields)


def _received(data):
    if not isinstance(data, dict) or data.get("error"):
        raise OllamaError("Ollama returned a stream error")
    msg = data.get("message") or {}
    if not isinstance(msg, dict):
        raise OllamaError("Ollama returned an invalid message")
    parts = []
    if isinstance(msg.get("thinking"), str) and msg["thinking"]:
        parts.append(_block("thinking", thinking=msg["thinking"]))
    if isinstance(msg.get("content"), str) and msg["content"]:
        parts.append(_block("text", text=msg["content"]))
    for call in msg.get("tool_calls") or []:
        function = call.get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not isinstance(function.get("arguments"), dict):
            raise OllamaError("Ollama returned an incomplete tool request")
        parts.append(_block("tool_use", id=f"ollama_{uuid4().hex}", name=function["name"],
                            input=function["arguments"]))
    return parts


def _final(parts, data):
    reason = data.get("done_reason")
    if reason != "refusal" and not any(part.type in ("text", "tool_use") for part in parts):
        raise OllamaError("Ollama finished without a reply or tool call")
    stop = {"length": "max_tokens", "refusal": "refusal"}.get(reason, "end_turn")
    return SimpleNamespace(content=parts, stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=data.get("prompt_eval_count"),
                                                 output_tokens=data.get("eval_count")))


def _check(response):
    if response.status_code != 200:
        raise OllamaError(f"Ollama HTTP {response.status_code}")


class _OllamaStream:
    def __init__(self, http, payload):
        self._request = http.stream("POST", "api/chat", json=payload)
        self._response = None
        self._message = None

    def __enter__(self):
        self._response = self._request.__enter__()
        try:
            _check(self._response)
        except OllamaError:
            self._request.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        return self._request.__exit__(*exc)

    def close(self):
        if self._response is not None:
            self._response.close()

    def __iter__(self):
        parts = []
        for line in self._response.iter_lines():
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except ValueError:
                raise OllamaError("Ollama returned invalid streaming JSON") from None
            for part in _received(data):
                parts.append(part)
                if part.type == "text":
                    yield _block("text", text=part.text)
                elif part.type == "tool_use":
                    yield _block("content_block_start", content_block=part)
            if data.get("done") is True:
                self._message = _final(parts, data)
                return
        raise OllamaError("Ollama closed the stream before completing the reply")

    def get_final_message(self):
        if self._message is None:
            raise OllamaError("Ollama reply was interrupted")
        return self._message


class OllamaClient:
    def __init__(self, base_url, api_key=None, *, timeout=30.0, num_ctx=None, transport=None):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.http = httpx.Client(base_url=base_url, headers=headers, follow_redirects=False,
                                 timeout=httpx.Timeout(timeout, connect=min(timeout, 5)), transport=transport)
        self.messages = self
        self.num_ctx = num_ctx

    def close(self):
        self.http.close()

    def preload(self, model):
        response = self.http.post("api/chat", json=_payload(model, [], num_ctx=self.num_ctx, stream=False))
        _check(response)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def stream(self, *, model, messages, system=None, tools=(), max_tokens=512, think=False, **_):
        return _OllamaStream(self.http, _payload(model, messages, system=system, tools=tools,
                                                  max_tokens=max_tokens, think=think, num_ctx=self.num_ctx, stream=True))

    def create(self, *, model, messages, system=None, tools=(), max_tokens=512, think=False, **_):
        response = self.http.post("api/chat", json=_payload(model, messages, system=system, tools=tools,
                                                              max_tokens=max_tokens, think=think, num_ctx=self.num_ctx,
                                                              stream=False))
        _check(response)
        data = response.json()
        if not isinstance(data, dict) or data.get("done") is not True:
            raise OllamaError("Ollama did not complete the reply")
        return _final(_received(data), data)
