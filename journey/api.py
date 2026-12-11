"""Journey Engine over HTTP (for the dashboard, WhatsApp worker and anything not in-process).

Run:  make journey   (http://localhost:8002/docs; needs the Twin on :8001)
"""

from __future__ import annotations

from typing import Any, Literal
import hmac

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from safety.conversation import ConversationCue

from .engine import TOOL_SPECS, JourneyEngine, ToolRefused
from .voice_state import VoiceConflict, worker_key

load_dotenv()

CONTRACT_VERSION = 3  # 3 = Stage 3: actor on tool calls, /sessions/{id}/safety, GET /sessions/{id}


class SessionIn(BaseModel):
    phone: str | None = Field(default=None, description="Caller ID; omit if withheld")
    channel: str = "voice"


class ToolIn(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)
    # Set by the agent process, never by the model: "sentinel" for deterministic safety actions.
    actor: Literal["ai", "sentinel", "system"] = "ai"
    voice_epoch: int | None = Field(default=None, ge=0)


class VoiceRegistration(BaseModel):
    room: str = Field(pattern=r"^sahay-[a-f0-9]{32}$")
    identity: str = Field(pattern=r"^caller-[a-f0-9]{32}$")
    receipt_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class VoiceInput(BaseModel):
    epoch: int = Field(ge=1)
    event: Literal["start", "review", "complete", "readback"]
    hold_id: str | None = Field(default=None, max_length=64)
    confirmed: bool = False


class VoiceParticipant(BaseModel):
    identity: str = Field(pattern=r"^staff-[a-f0-9]{32}$")


class AcousticEvidence(BaseModel):
    breath_events: int = Field(ge=2, le=30)
    voiced_ms: int = Field(ge=280, le=8000)


class ConversationReview(BaseModel):
    cue: ConversationCue
    symptom_turns: int = Field(ge=1, le=4)
    help_turns: int = Field(ge=0, le=4)
    emotion_supported: bool


class ClassifierReview(BaseModel):
    label: Literal["URGENT", "EMERGENCY"]
    source: Literal["adaption-local", "adaption-cloud", "dialogue"] = "dialogue"


class TranscriptReview(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def require_voice(key: str | None):
    expected = worker_key()
    if not expected or not key or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(403, "Voice worker authentication required")


class SafetyIn(BaseModel):
    kind: str
    data: dict[str, Any] = Field(default_factory=dict)
    actor: Literal["sentinel", "system", "ai"] = "sentinel"


class UrgencyIn(BaseModel):
    urgency: str
    staff_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class ResolveEscalationIn(BaseModel):
    staff_id: str = Field(min_length=1)
    note: str = Field(min_length=1)
    urgency: str | None = None


class DedupeIn(BaseModel):
    staff_id: str = Field(min_length=1)
    decision: str
    patient_ref: str | None = None


class NoteIn(BaseModel):
    staff_id: str = Field(min_length=1)
    note: str = Field(min_length=1)


def create_app(engine: JourneyEngine | None = None) -> FastAPI:
    eng = engine or JourneyEngine()
    app = FastAPI(title="Sahay Journey Engine", version="1.0",
                  description="State machine + verification + guarded tools + hash-chained audit log.")
    app.state.engine = eng

    @app.exception_handler(ToolRefused)
    async def _refused(_req, exc: ToolRefused):
        status = 422 if exc.code in ("invalid_input", "staff_required") else 409
        return JSONResponse(status_code=status, content={"error": exc.code, "message": exc.message, **exc.extra})

    @app.exception_handler(VoiceConflict)
    async def _conflict(_req, exc):
        return JSONResponse(status_code=409, content={"error": exc.code, "message": str(exc)})

    @app.exception_handler(KeyError)
    async def _missing(_req, exc: KeyError):
        return JSONResponse(status_code=404, content={"error": "not_found", "message": f"{exc.args[0]} not found"})

    @app.get("/health")
    def health():
        # contract: bumped when the agent needs a new route; the agent refuses an older server
        return {"status": "ok", "contract": CONTRACT_VERSION}

    @app.get("/tools")
    def tools():
        return {name: {"description": s.description, "states": sorted(s.states), "min_level": s.min_level.name,
                       "allowed_when_escalated": s.allowed_when_escalated} for name, s in TOOL_SPECS.items()}

    @app.post("/sessions", status_code=201)
    def open_session(body: SessionIn):
        return eng.open_session(body.phone, body.channel)

    @app.get("/sessions/{session_id}")
    def session(session_id: str):
        return eng.session_snapshot(session_id)

    @app.get("/sessions/{session_id}/tools")
    def allowed(session_id: str):
        return {"allowed_tools": eng.allowed_tools(session_id)}

    @app.post("/sessions/{session_id}/tools/{tool}")
    def call_tool(session_id: str, tool: str, body: ToolIn, x_voice_key: str | None = Header(default=None)):
        if body.voice_epoch is not None or eng.voice.get(session_id=session_id):
            require_voice(x_voice_key)
        return eng.call(session_id, tool, body.args, actor=body.actor, voice_epoch=body.voice_epoch)

    @app.post("/sessions/{session_id}/voice", status_code=201)
    def register_voice(session_id: str, body: VoiceRegistration, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        eng.voice.register(session_id, body.room, body.identity, body.receipt_hash)
        return {"registered": True}

    @app.get("/sessions/{session_id}/voice")
    def voice_snapshot(session_id: str, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        row = eng.voice.get(session_id=session_id)
        if not row:
            raise KeyError(session_id)
        return {k: row[k] for k in ("handoff", "staff_identity", "epoch", "write_status")}

    @app.post("/sessions/{session_id}/voice/input")
    def voice_input(session_id: str, body: VoiceInput, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        row = eng.voice.input(session_id, **body.model_dump())
        return {"epoch": row["epoch"], "phase": row["phase"], "confirmed": bool(row["confirmed_hold"])}

    @app.post("/sessions/{session_id}/voice/disconnect")
    def voice_disconnect(session_id: str, body: VoiceParticipant, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        if eng.voice.disconnect(session_id, body.identity):
            eng.record_safety(session_id, "voice_handoff", {"status": "staff_disconnected"}, "system")
        return {"ok": True}

    @app.post("/sessions/{session_id}/voice/acoustic-review")
    def acoustic_review(session_id: str, evidence: AcousticEvidence, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        return eng.request_acoustic_nurse(session_id, **evidence.model_dump())

    @app.post("/sessions/{session_id}/voice/transcript-review")
    def transcript_review(session_id: str, evidence: TranscriptReview, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        return eng.request_transcript_safety(session_id, evidence.text)

    @app.post("/sessions/{session_id}/voice/conversation-review")
    def conversation_review(session_id: str, evidence: ConversationReview, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        return eng.request_conversation_nurse(session_id, **evidence.model_dump())

    @app.post("/sessions/{session_id}/voice/classifier-review")
    def classifier_review(session_id: str, evidence: ClassifierReview, x_voice_key: str | None = Header(default=None)):
        require_voice(x_voice_key)
        return eng.request_classifier_nurse(session_id, evidence.label, evidence.source)

    @app.post("/sessions/{session_id}/safety", status_code=201)
    def safety(session_id: str, body: SafetyIn, x_voice_key: str | None = Header(default=None)):
        eng.session(session_id)  # unknown session -> 404
        if eng.voice.get(session_id=session_id):
            require_voice(x_voice_key)
        return eng.record_safety(session_id, body.kind, body.data, body.actor)

    @app.get("/journeys/{journey_id}")
    def journey(journey_id: str):
        j = eng.journey(journey_id)
        return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in j.items() if k != "phone_hash"}

    @app.get("/journeys/{journey_id}/events")
    def events(journey_id: str):
        eng.journey(journey_id)  # 404 for an unknown journey, not an empty list
        return eng.events(journey_id)

    @app.get("/journeys/{journey_id}/verify")
    def verify(journey_id: str):
        eng.journey(journey_id)
        return eng.verify_chain(journey_id).as_dict()

    @app.get("/tasks")
    def tasks(status: str | None = "open", journey_id: str | None = None):
        return eng.tasks(journey_id, status)

    # -- human actions (the dashboard calls these; every one is logged with the staff id)
    @app.post("/journeys/{journey_id}/urgency")
    def set_urgency(journey_id: str, body: UrgencyIn):
        return eng.set_urgency(journey_id, body.urgency, "human", body.reason, body.staff_id)

    @app.post("/journeys/{journey_id}/resolve-escalation")
    def resolve_escalation(journey_id: str, body: ResolveEscalationIn):
        return eng.human_resolve_escalation(journey_id, body.staff_id, body.note, body.urgency)

    @app.post("/tasks/{task_id}/dedupe")
    def dedupe(task_id: str, body: DedupeIn):
        return eng.human_resolve_dedupe(task_id, body.staff_id, body.decision, body.patient_ref)

    @app.post("/tasks/{task_id}/resolve")
    def resolve(task_id: str, body: NoteIn):
        return eng.resolve_task(task_id, body.staff_id, body.note)

    return app

# Run with:  uvicorn journey.api:create_app --factory --port 8002
