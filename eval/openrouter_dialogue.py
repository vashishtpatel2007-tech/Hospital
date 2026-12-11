"""Compare dialogue models on fixed synthetic Sahay turns without accessing patient data."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from statistics import median
from time import perf_counter

from dotenv import load_dotenv
import httpx

from agent.llm import LLMConfig, LLMFailure, default_client, stream_reply
from agent.prompt import VOICE_SYSTEM_PROMPT
from agent.tools import build_tools


MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
STATE = "Today in India is Friday, 2026-12-11. Journey state: INTAKE. Verification: MEDIUM for a fictional patient."


@dataclass(frozen=True)
class Case:
    language: str
    text: str
    tool: str
    arguments: dict[str, str]


CASES = (
    Case("English", "I'd feel more comfortable with a woman dermatologist. Who could I see?",
         "find_doctors", {"department_id": "DERM", "gender": "female"}),
    Case("Hindi", "मैं शनिवार की सुबह सामान्य चिकित्सा में कोई खाली समय ढूँढ रही हूँ।",
         "get_slots", {"department_id": "GENM", "date_from": "2026-12-12", "part_of_day": "morning"}),
    Case("Hinglish", "Is Friday ko nahi. Agle Monday afternoon mein cardiology ka koi slot dekh lo.",
         "get_slots", {"department_id": "CARD", "date_from": "2026-12-14", "part_of_day": "afternoon"}),
    Case("Kannada", "ಚರ್ಮರೋಗ ವಿಭಾಗದಲ್ಲಿ ಮಹಿಳಾ ವೈದ್ಯರು ಯಾರಾದರೂ ಇದ್ದಾರೆಯೇ?",
         "find_doctors", {"department_id": "DERM", "gender": "female"}),
    Case("English", "Please see if there's an ENT appointment this Sunday in the afternoon.",
         "get_slots", {"department_id": "ENT", "date_from": "2026-12-13", "part_of_day": "afternoon"}),
    Case("Hindi", "क्या हृदय रोग विभाग में कोई महिला डॉक्टर हैं?",
         "find_doctors", {"department_id": "CARD", "gender": "female"}),
)


@dataclass
class Result:
    calls: list[tuple[str, dict]]
    first_ms: int | None
    total_ms: int
    error: str = ""


def openrouter_turn(client: httpx.Client, model: str, case: Case, tools: list[dict]) -> Result:
    start = perf_counter()
    first = None
    calls: dict[int, dict[str, str]] = {}
    finish = None
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": f"{VOICE_SYSTEM_PROMPT}\n\n{STATE}"},
                     {"role": "user", "content": case.text}],
        "tools": [{"type": "function", "function": {
            "name": t["name"], "description": t["description"], "parameters": t["input_schema"],
        }} for t in tools],
        "provider": {"allow_fallbacks": False, "require_parameters": True},
        "reasoning": {"enabled": False},
        "temperature": 0,
        "max_tokens": 192,
        "stream": True,
    }
    try:
        with client.stream("POST", ENDPOINT, json=payload) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data: "):
                    continue
                content = line.removeprefix("data: ")
                if content == "[DONE]":
                    break
                event = json.loads(content)
                if event.get("error"):
                    raise ValueError("OpenRouter returned a streaming error")
                for choice in event.get("choices", []):
                    delta = choice.get("delta") or {}
                    if first is None and (delta.get("content") or delta.get("tool_calls")):
                        first = round((perf_counter() - start) * 1000)
                    for part in delta.get("tool_calls") or []:
                        call = calls.setdefault(part["index"], {"name": "", "arguments": ""})
                        for field, value in (part.get("function") or {}).items():
                            if field in call and isinstance(value, str):
                                call[field] += value
                    finish = choice.get("finish_reason") or finish
        if finish not in {"tool_calls", "stop"}:
            raise ValueError(f"Incomplete response ({finish or 'no finish reason'})")
        result = [(call["name"], json.loads(call["arguments"])) for call in calls.values()]
        if any(not name or not isinstance(args, dict) for name, args in result):
            raise ValueError("Invalid tool request")
        return Result(result, first, round((perf_counter() - start) * 1000))
    except (httpx.HTTPError, ValueError, KeyError) as error:
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else type(error).__name__
        return Result([], first, round((perf_counter() - start) * 1000), str(status))


def ollama_turn(client, config: LLMConfig, case: Case, tools: list[dict]) -> Result:
    start = perf_counter()
    first = None
    try:
        events = stream_reply(client, config, system=f"{VOICE_SYSTEM_PROMPT}\n\n{STATE}",
                              tools=tools, messages=[{"role": "user", "content": case.text}], allow_filler=False)
        for event in events:
            if event.ttft_ms is not None and first is None:
                first = event.ttft_ms
            if event.message is not None:
                calls = [(p.name, p.input) for p in event.message.content if p.type == "tool_use"]
                return Result(calls, first, round((perf_counter() - start) * 1000))
        return Result([], first, round((perf_counter() - start) * 1000), "incomplete")
    except LLMFailure as error:
        return Result([], first, round((perf_counter() - start) * 1000), error.kind)


def run_cases(name, request):
    scopes = {"find_doctors", "get_slots", "create_callback", "transfer_to_human", "list_departments"}
    tools = [tool for tool in build_tools() if tool["name"] in scopes]
    hits = 0
    latencies = []
    for case in CASES:
        result = request(case, tools)
        correct = len(result.calls) == 1 and any(
            tool == case.tool and all(args.get(k) == v for k, v in case.arguments.items())
            for tool, args in result.calls
        )
        hits += correct
        if result.first_ms is not None:
            latencies.append(result.first_ms)
        print(f"{name} | {case.language} | {case.tool} | {'PASS' if correct else result.error or 'WRONG CALL'}"
              f" | first {result.first_ms} ms | total {result.total_ms} ms", flush=True)
    latency = f"{median(latencies):.0f} ms" if latencies else "unavailable"
    print(f"{name}: {hits}/{len(CASES)} tool calls correct. Median first content or tool delta: {latency}.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-ollama", action="store_true", help="Run the same cases against the current local model")
    args = parser.parse_args()
    load_dotenv()
    model = os.getenv("OPENROUTER_MODEL") or MODEL
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        parser.error("Set OPENROUTER_API_KEY in the ignored .env file.")
    if model != MODEL:
        parser.error(f"This benchmark is pinned to {MODEL}.")
    with httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=12, trust_env=False) as client:
        run_cases("Nemotron", lambda case, tools: openrouter_turn(client, model, case, tools))
    if args.with_ollama:
        config = LLMConfig(provider="ollama", max_tokens=192, first_output_timeout=7, total_timeout=14)
        with default_client(provider="ollama", timeout=14) as client:
            run_cases("Ollama", lambda case, tools: ollama_turn(client, config, case, tools))


if __name__ == "__main__":
    main()
