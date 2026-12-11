"""Synthetic voice workflows with fixed prompts and fictional hospital results."""

import asyncio
from dataclasses import dataclass
import json
import logging
import os
import re
from time import perf_counter

import httpx

from agent.llm import LLMConfig, default_client, stream_reply
from agent.tools import build_tools

AGENT_NAME = "sahay-dialogue-demo"
PROVIDERS = {"dialogue-qwen": "qwen", "dialogue-nemotron": "nemotron", "dialogue-booking": "nemotron"}
QUESTION = "Could you help me find a female dermatologist?"
NEMOTRON_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DIRECTORY = [{"name": "Dr. Mira Rao", "department": "Dermatology"}]
SYSTEM = (
    "You are demonstrating a fictional hospital directory. For this question call find_doctors "
    "with department_id DERM and gender female. After getting the result, answer in one brief, "
    "friendly spoken sentence using the returned name and specialty. Do not suggest treatment or "
    "claim that anything was booked. Return one sentence with no markdown."
)
TOOL = next(tool for tool in build_tools() if tool["name"] == "find_doctors")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DemoReply:
    text: str
    backend: str
    tool_ms: int


@dataclass(frozen=True)
class BookingTurn:
    text: str
    clip: str
    tool: str
    arguments: dict
    reply: str

    @property
    def system(self):
        return ("This is a fictional receptionist exercise. Call the provided function with "
                f"these exact arguments: {json.dumps(self.arguments)}.")

    def schema(self):
        properties = {name: {"type": "boolean" if isinstance(value, bool) else "string"}
                      for name, value in self.arguments.items()}
        return {
            "name": self.tool, "description": "Advance the fictional booking by one step.",
            "input_schema": {"type": "object", "properties": properties, "required": list(properties),
                             "additionalProperties": False},
        }


BOOKING = (
    BookingTurn("Can you check for a dermatology appointment on Tuesday morning?", "nemotron-find-time",
                "get_slots", {"department": "dermatology", "day": "Tuesday", "time": "morning"},
                "I have Tuesday at nine thirty. Would that time work for you?"),
    BookingTurn("Tuesday at nine thirty works for me.", "nemotron-pick-time",
                "hold_slot", {"slot_id": "demo-tuesday-0930"},
                "I've held Tuesday at nine thirty for dermatology. Please say yes to confirm."),
    BookingTurn("Yes, please confirm that appointment.", "nemotron-confirm",
                "book_appointment", {"slot_id": "demo-tuesday-0930", "patient_confirmed": True},
                "You're booked for dermatology on Tuesday at nine thirty."),
)


def nemotron_configured() -> bool:
    return any(os.getenv(name, "").strip() for name in ("NVIDIA_API_KEY", "OPENROUTER_API_KEY"))


def is_demo_question(transcript: str, question: str = QUESTION) -> bool:
    def words(text):
        text = re.sub(r"\b9\s*[:.]\s*30\b", "nine thirty", text.lower())
        return re.findall(r"[a-z0-9]+", text)

    return words(transcript) == words(question)


def fictional_directory(name: str, arguments: dict) -> str:
    if name != TOOL["name"] or not isinstance(arguments, dict) or any(
        arguments.get(field) != value for field, value in {"department_id": "DERM", "gender": "female"}.items()
    ):
        raise ValueError("Unexpected directory query")
    return json.dumps(DIRECTORY)


def qwen(initial: list, mark_tool) -> str:
    cfg = LLMConfig(provider="ollama", max_tokens=128, first_output_timeout=8, total_timeout=12, thinking="off")

    def complete(client, messages):
        return next(event.message for event in stream_reply(
            client, cfg, system=SYSTEM, tools=[TOOL], messages=messages, allow_filler=False
        ) if event.message is not None)

    with default_client(provider="ollama", timeout=12) as client:
        first = complete(client, initial)
        call, = [block for block in first.content if block.type == "tool_use"]
        data = fictional_directory(call.name, call.input)
        mark_tool()
        reply = complete(client, [*initial,
            {"role": "assistant", "content": [call]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call.id, "content": data}]},
        ])
    if reply.stop_reason != "end_turn":
        raise ValueError("Incomplete final reply")
    return "".join(block.text for block in reply.content if block.type == "text")


async def nemotron_request(client, url, api_key, model, options, started, turn: BookingTurn | None = None) -> tuple[str, int]:
    # The provider sees the fixed question and fictional directory only.
    spec = turn.schema() if turn else TOOL
    tool = {"type": "function", "function": {"name": spec["name"], "description": spec["description"],
                                            "parameters": spec["input_schema"]}}
    messages = [{"role": "system", "content": turn.system if turn else SYSTEM},
                {"role": "user", "content": turn.text if turn else QUESTION}]

    async def complete(history):
        response = await client.post(url, headers={"Authorization": "Bearer " + api_key}, json={
            "model": model, "messages": history, "tools": [tool], "temperature": 0, "max_tokens": 128, **options,
            **({"tool_choice": "required"} if turn and len(history) == 2 else {}),
        })
        response.raise_for_status()
        return response.json()["choices"][0]

    choice = await complete(messages)
    if choice["finish_reason"] != "tool_calls":
        raise ValueError("Expected a directory query")
    call, = choice["message"]["tool_calls"]
    name = call["function"]["name"]
    arguments = json.loads(call["function"]["arguments"])
    if turn:
        if name != turn.tool or arguments != turn.arguments:
            raise ValueError("Unexpected synthetic booking request")
        if turn.tool == "book_appointment" and arguments["patient_confirmed"] is not True:
            raise ValueError("Expected explicit confirmation")
        return turn.reply, round((perf_counter() - started) * 1000)
    data = fictional_directory(name, arguments)
    tool_ms = round((perf_counter() - started) * 1000)
    reply = await complete([*messages, {"role": "assistant", "content": None, "tool_calls": [call]},
                            {"role": "tool", "tool_call_id": call["id"], "content": data}])
    if reply["finish_reason"] != "stop":
        raise ValueError("Incomplete final reply")
    return validated_reply(reply["message"]["content"]), tool_ms


def validated_reply(reply) -> str:
    if (not isinstance(reply, str) or len(reply) > 220
            or "mira rao" not in reply.lower() or "dermatolog" not in reply.lower()):
        raise ValueError("Reply did not match the fictional directory")
    return " ".join(reply.split())


async def nemotron(started, turn: BookingTurn | None = None) -> DemoReply:
    providers = (
        ("nvidia", "NVIDIA_API_KEY", NVIDIA_URL, NEMOTRON_MODEL,
         {"chat_template_kwargs": {"enable_thinking": False, "force_nonempty_content": True}}),
        ("openrouter", "OPENROUTER_API_KEY", OPENROUTER_URL, NEMOTRON_MODEL + ":free",
         {"provider": {"allow_fallbacks": False, "require_parameters": True}, "reasoning": {"enabled": False}}),
    )
    last_error = None
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3), trust_env=False) as client:
        for backend, key_name, url, model, options in providers:
            key = os.getenv(key_name, "").strip()
            if not key:
                continue
            try:
                async with asyncio.timeout(4.5 if backend == "nvidia" else 5.0):
                    reply, tool_ms = await nemotron_request(client, url, key, model, options, started, turn)
                return DemoReply(reply, backend, tool_ms)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status not in {401, 402, 403, 404, 408, 429} and status < 500:
                    raise
                last_error = exc
                log.warning("Synthetic Nemotron provider %s returned HTTP %s", backend, status)
            except (TimeoutError, httpx.TransportError, ValueError, KeyError, TypeError, IndexError) as exc:
                last_error = exc
                log.warning("Synthetic Nemotron provider %s failed (%s)", backend, type(exc).__name__)
    if last_error is not None:
        raise last_error
    raise RuntimeError("Synthetic Nemotron credentials are missing")


async def answer(provider: str, turn: BookingTurn | None = None) -> DemoReply:
    started = perf_counter()
    if provider == "nemotron":
        return await nemotron(started, turn)
    tool_ms = 0

    def mark_tool():
        nonlocal tool_ms
        tool_ms = round((perf_counter() - started) * 1000)

    reply = await asyncio.to_thread(qwen, [{"role": "user", "content": QUESTION}], mark_tool)
    return DemoReply(validated_reply(reply), "ollama", tool_ms)
