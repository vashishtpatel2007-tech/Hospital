"""Same-origin patient demo and supervisor console. Serve on loopback."""
from datetime import timedelta
from dataclasses import dataclass
from time import monotonic
import hmac
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from threading import RLock
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from livekit import api
from pydantic import BaseModel, Field
from sqlalchemy import select

from agent.llm import credential_issue, model_provider
from core.timeutil import real_now_ist
from journey import store
from journey.engine import ToolRefused
from journey.states import Level, Urgency
from journey.twin_client import TwinUnavailable, TwinError
from journey.voice_state import VoiceConflict, receipt_hash
from knowledge.catalog import all_policies
from voice.dialogue_demo import AGENT_NAME as DIALOGUE_DEMO_AGENT, PROVIDERS as DIALOGUE_DEMO_PROVIDERS, nemotron_configured
from .demo import PHONE, Rehearsal
from .messages import reconcile

ROOT = Path(__file__).parent


def mount_call_pages(app):
    @app.get("/", include_in_schema=False)
    def index():
        return RedirectResponse("/patient/")

    @app.get("/patient/", include_in_schema=False)
    def patient_page():
        return FileResponse(ROOT / "static" / "patient.html")

    @app.get("/supervisor/dashboard", include_in_schema=False)
    def supervisor_page():
        return FileResponse(ROOT / "static" / "supervisor.html")

    @app.get("/supervisor/", include_in_schema=False)
    def supervisor_index():
        return RedirectResponse("/supervisor/dashboard")

    @app.get("/console", include_in_schema=False)
    @app.get("/console/", include_in_schema=False)
    def console_index():
        return RedirectResponse("/supervisor/dashboard")


@dataclass(frozen=True)
class CallRoom:
    expires: float
    started_at: str
    caller_hash: str


class Turn(BaseModel):
    text: str = Field(min_length=1, max_length=1500)


class StaffAction(BaseModel):
    note: str = Field(min_length=1, max_length=250)
    urgency: str | None = None


class StaffClaim(BaseModel):
    name: str = Field(min_length=2, max_length=48, pattern=r"^[^\r\n]+$")
    takeover: bool = False


class MediaReceipt(BaseModel):
    receipt: str = Field(min_length=32, max_length=80)
    peer: str = Field(pattern=r"^(caller|staff)-[a-f0-9]{32}$")


class StaffRelease(BaseModel):
    identity: str = Field(pattern=r"^staff-[a-f0-9]{32}$")


class CallerHangup(BaseModel):
    receipt: str = Field(min_length=32, max_length=80)


def require_staff(key: str | None, demo: bool):
    expected = os.getenv("SAHAY_STAFF_KEY")
    if expected and key and hmac.compare_digest(key.encode(), expected.encode()):
        return
    if demo and not expected:
        return
    raise HTTPException(403, "Enter the supervisor key")


def build_console(engine, *, demo: bool, demo_codes: dict[str, str]):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    active: dict[str, Rehearsal] = {}
    rooms: dict[str, CallRoom] = {}
    pending_room_names: set[str] = set()
    review_token = os.getenv("SAHAY_VOICE_REVIEW_TOKEN", "") if demo else ""
    review_used = False
    room_guard = RLock()
    guard = RLock()
    live = credential_issue() is None and all(os.getenv(k) for k in (
        "SARVAM_API_KEY", "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "SAHAY_STAFF_KEY"
    ))

    @app.exception_handler(ToolRefused)
    async def refused(_request, exc):
        return JSONResponse({"detail": exc.message}, status_code=409)

    @app.exception_handler(VoiceConflict)
    async def voice_conflict(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/config")
    def config():
        return {"rehearsal": demo, "live_voice_configured": live, "model_provider": model_provider(),
                "dialogue_demo_configured": demo and live and nemotron_configured(),
                "staff_key_required": bool(os.getenv("SAHAY_STAFF_KEY"))}

    @app.get("/rehearsal", include_in_schema=False)
    def rehearsal_page():
        if not demo:
            raise HTTPException(404)
        return FileResponse(ROOT / "rehearsal.html")

    @app.get("/api/policies")
    def policies():
        return JSONResponse([{"id": p.id, "title": p.title, "text": p.en, "revision": p.revision} for p in all_policies()],
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/rehearsal/{scenario}")
    def start(scenario: str):
        if not demo or scenario not in PHONE:
            raise HTTPException(404)
        with guard:
            if len(active) >= 24:
                raise HTTPException(429, "End an active rehearsal first")
            call = Rehearsal(engine, scenario, demo_codes)
            result = call.start()
            active[call.agent.session_id] = call
            return result

    @app.post("/api/rehearsal/{session}/turn")
    def turn(session: str, body: Turn):
        with guard:
            if session not in active:
                raise HTTPException(404, "Call has ended")
            return active[session].turn(body.text)

    @app.delete("/api/rehearsal/{session}")
    def hangup(session: str):
        with guard:
            call = active.pop(session, None)
            if call:
                call.agent.hangup()
        return {"ended": True}

    def board_data(*, staff_board: bool):
        sc, jc = store.sessions.c, store.journeys.c
        vc = store.voice_calls.c
        joined = store.sessions.join(store.journeys, sc.journey_id == jc.id).outerjoin(
            store.voice_calls, vc.session_id == sc.id)
        query = select(sc.id, sc.channel, sc.started_at, sc.ended_at, sc.level, sc.patient_ref,
                       jc.id.label("journey"), jc.patient_ref.label("journey_patient"), jc.state, jc.urgency,
                       jc.escalated, vc.room, vc.handoff, vc.staff_name, vc.write_status, vc.phase
                       ).select_from(joined)
        if staff_board:
            query = query.where(sc.channel == "voice", vc.session_id.is_not(None))
        with engine.read_engine.connect() as conn:
            rows = conn.execute(query.order_by(sc.ended_at.is_not(None), sc.started_at.desc())
                                .limit(100 if staff_board else 30)).mappings().all()
        calls = []
        with room_guard:
            for row in rows:
                call = {k: row[k] for k in ("id", "channel", "started_at", "ended_at", "journey", "state", "escalated")}
                call["urgency"] = Urgency(row["urgency"]).name
                if row["room"]:
                    pending_room_names.discard(row["room"])
                    call.update({k: row[k] for k in ("handoff", "staff_name", "write_status", "phase")})
                    if row["ended_at"] is None and row["room"] in rooms:
                        call["room"] = row["room"]
                    elif row["ended_at"]:
                        rooms.pop(row["room"], None)
                if staff_board:
                    verified = bool(row["patient_ref"] and row["patient_ref"] == row["journey_patient"]
                                    and row["level"] >= Level.MEDIUM and not row["ended_at"])
                    call["verified"] = verified
                    call["patient_id"] = row["patient_ref"] if verified else None
                calls.append(call)
            incoming = [{"id": name, "started_at": rooms[name].started_at} for name in sorted(pending_room_names)
                        if name in rooms and rooms[name].expires - monotonic() > 3540]
        tasks = [{k: t[k] for k in ("id", "journey_id", "kind", "reason", "sla_due")} |
                 {"urgency": Urgency(t["urgency"]).name} for t in engine.tasks()[:30]]
        return {"calls": calls, "tasks": tasks, "incoming": incoming if staff_board else []}

    @app.get("/api/board")
    def board(x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        return board_data(staff_board=False)

    @app.get("/api/supervisor/board")
    def supervisor_board(x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, False)
        return JSONResponse(jsonable_encoder(board_data(staff_board=True)), headers={"Cache-Control": "no-store"})

    @app.get("/api/audit/{journey}")
    def audit(journey: str, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        try:
            report = engine.verify_chain(journey)
        except (KeyError, LookupError):
            raise HTTPException(404, "Journey not found")
        events = []
        for event in engine.events(journey)[-60:]:
            payload = event["payload"]
            fields = ("tool", "code", "ok", "error", "kind", "source", "from", "to", "urgency",
                      "first_text_ms", "first_reply_ms", "status", "revision", "cue", "flag", "model_label",
                      "symptom_turns", "help_turns", "emotion_supported")
            events.append({k: event[k] for k in ("seq", "ts", "actor", "type")} |
                          {"detail": {k: payload[k] for k in fields if k in payload}})
        return {"chain": report.as_dict(), "events": events}

    @app.get("/api/staff/sessions/{session}/patient-history")
    def patient_history(session: str, x_staff_key: str | None = Header(default=None),
                        limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0, le=5000)):
        require_staff(x_staff_key, False)
        try:
            result = engine.staff_patient_history(session, limit=limit, offset=offset)
        except KeyError:
            raise HTTPException(404, "Call session not found")
        except TwinUnavailable:
            raise HTTPException(503, "Hospital records are temporarily unavailable")
        except TwinError as error:
            if error.status == 404:
                raise HTTPException(404, "Patient record not found")
            raise HTTPException(502, "Hospital records could not be retrieved")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/staff/{journey}/resolve")
    def resolve(journey: str, body: StaffAction, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        try:
            result = engine.human_resolve_escalation(journey, "console-supervisor", body.note, body.urgency)
        except KeyError:
            raise HTTPException(404, "Journey not found")
        return {"escalated": result["escalated"]}

    @app.post("/api/staff/tasks/{task}/resolve")
    def resolve_task(task: str, body: StaffAction, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        try:
            return {"status": engine.resolve_task(task, "console-supervisor", body.note)["status"]}
        except KeyError:
            raise HTTPException(404, "Task not found")

    @app.post("/api/staff/{journey}/advance/{state}")
    def advance(journey: str, state: str, body: StaffAction, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        if not demo:
            raise HTTPException(404)
        if state == "ARRIVED":
            journey_info = engine.journey(journey)
            if journey_info["state"] not in ("BOOKED", "CONFIRMED", "PREPARED"):
                raise HTTPException(409, "This visit is not ready for check-in")
            appointment = json.loads(journey_info["context"]).get("appointment_id")
            if not appointment:
                raise HTTPException(409, "No appointment is linked to this journey")
            try:
                if engine.twin.appointment(appointment)["status"] != "arrived":
                    engine.twin.arrive(appointment)
            except TwinError as exc:
                raise HTTPException(409, exc.message) from exc
            except TwinUnavailable as exc:
                raise HTTPException(503, "Hospital check-in is unavailable") from exc
        return {"state": engine.system_advance(journey, state, body.note)["state"]}

    @app.post("/api/chaos/{enabled}")
    def chaos(enabled: bool, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        if not demo:
            raise HTTPException(404)
        try:
            return engine.twin.set_demo_outage(enabled)
        except (TwinUnavailable, TwinError):
            raise HTTPException(503, "Demo controls are unavailable")

    @app.get("/api/demo-otp")
    def demo_otp(x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        return {"new_patient_code": demo_codes.get(PHONE["new"]) if demo else None}

    @app.get("/api/messages")
    def messages(x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        if not demo:
            raise HTTPException(404)
        try:
            return reconcile(engine)
        except (TwinUnavailable, TwinError):
            raise HTTPException(503, "Hospital system is unavailable")

    @app.post("/api/clock/{minutes}")
    def clock(minutes: int, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        if not demo or not 1 <= minutes <= 10080:
            raise HTTPException(404)
        try:
            return engine.twin.advance_demo_clock(minutes)
        except (TwinUnavailable, TwinError):
            raise HTTPException(503, "Demo clock is unavailable")

    @app.post("/api/voice/{scenario}")
    async def voice(scenario: str, x_staff_key: str | None = Header(default=None),
                    x_voice_review: str | None = Header(default=None),
                    accept_language: str = Header(default="")):
        nonlocal review_used
        review = x_voice_review is not None
        if review and (scenario != "patient" or not review_token or
                       not hmac.compare_digest(x_voice_review.encode(), review_token.encode())):
            raise HTTPException(403, "This voice review link is unavailable")
        dialogue_provider = DIALOGUE_DEMO_PROVIDERS.get(scenario)
        if dialogue_provider:
            if not demo:
                raise HTTPException(404)
            require_staff(x_staff_key, False)
            if dialogue_provider == "qwen" and model_provider() == "workflow":
                raise HTTPException(404)
            if dialogue_provider == "nemotron" and not nemotron_configured():
                raise HTTPException(503, "Configure NVIDIA or OpenRouter for the synthetic Nemotron demo")
        if not live or (not dialogue_provider and scenario != "patient" and
                        (not demo or scenario not in (*PHONE, "comparison"))):
            raise HTTPException(503, "Live voice needs the configured model, Sarvam, LiveKit and supervisor credentials")
        room = "sahay-" + uuid4().hex
        identity = "caller-" + uuid4().hex
        receipt = token_urlsafe(32)
        call_hash = receipt_hash(receipt)
        now = monotonic()
        with room_guard:
            for expired in [name for name, entry in rooms.items() if entry.expires <= now]:
                rooms.pop(expired)
                pending_room_names.discard(expired)
            if len(rooms) >= 24:
                raise HTTPException(429, "All call lines are busy. Please try again shortly.")
            if review:
                if review_used:
                    raise HTTPException(409, "This voice review link has already been used")
                review_used = True
            rooms[room] = CallRoom(now + 3600, real_now_ist().isoformat(), call_hash)
            if not dialogue_provider:
                pending_room_names.add(room)
        if dialogue_provider:
            agent_name = DIALOGUE_DEMO_AGENT
            metadata = {"identity": identity, "dialogue_demo": dialogue_provider}
            if scenario == "dialogue-booking":
                metadata["workflow"] = "booking"
        else:
            agent_name = "sahay"
            metadata = {"phone": PHONE.get(scenario), "identity": identity, "receipt_hash": call_hash}
            if scenario == "patient":
                locale = accept_language.partition(",")[0].partition(";")[0].partition("-")[0].strip().lower()
                metadata["initial_language"] = locale if locale in {"hi", "kn"} else "en"
            if review:
                metadata["voice_review"] = True
        try:
            async with api.LiveKitAPI() as client:
                await client.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(
                    agent_name=agent_name, room=room, metadata=json.dumps(metadata)))
        except Exception as exc:
            with room_guard:
                rooms.pop(room, None)
                pending_room_names.discard(room)
                if review:
                    review_used = False
            raise HTTPException(502, "Could not start a LiveKit room") from exc
        return grant(room, identity) | {"receipt": receipt}

    async def close_room(room: str):
        async with api.LiveKitAPI() as client:
            try:
                await client.room.delete_room(api.DeleteRoomRequest(room=room))
            except api.TwirpError as exc:
                if exc.code != "not_found":
                    raise HTTPException(502, "Call audio could not be disconnected") from exc
        with room_guard:
            rooms.pop(room, None)
            pending_room_names.discard(room)

    @app.delete("/api/voice/room/{room}")
    async def end_voice(room: str, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        if room in rooms:
            await close_room(room)
        return {"ended": True}

    @app.post("/api/voice/room/{room}/hangup")
    async def caller_hangup(room: str, body: CallerHangup):
        with room_guard:
            entry = rooms.get(room)
        if entry is not None:
            if not hmac.compare_digest(entry.caller_hash, receipt_hash(body.receipt)):
                raise HTTPException(403, "This call belongs to a different caller")
            await close_room(room)
        return {"ended": True}

    @app.post("/api/staff/room/{room}/monitor")
    def monitor(room: str, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, False)
        if not live or room not in rooms:
            raise HTTPException(404, "Live room not found")
        voice_state = engine.voice.get(room=room)
        if not voice_state or engine.session(voice_state["session_id"])["ended_at"] is not None:
            raise HTTPException(409, "The caller is no longer on the line")
        engine.record_safety(voice_state["session_id"], "voice_handoff", {"status": "supervisor_monitor_granted"}, "system")
        return grant(room, "monitor-" + uuid4().hex, publish=False)

    @app.post("/api/staff/room/{room}")
    def join(room: str, body: StaffClaim, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        if not live or room not in rooms:
            raise HTTPException(404, "Live room not found")
        name = body.name.strip()
        if len(name) < 2:
            raise HTTPException(422, "Enter the staff member's name")
        identity, receipt = "staff-" + uuid4().hex, token_urlsafe(32)
        token = grant(room, identity)
        state = engine.voice.claim(room, identity, name, receipt_hash(receipt), takeover=body.takeover)
        engine.record_safety(state["session_id"], "voice_handoff", {"status": "staff_accepted"}, "system")
        return token | {"receipt": receipt, "peer": state["caller_identity"], "identity": identity}

    @app.post("/api/voice/room/{room}/media")
    def media(room: str, body: MediaReceipt):
        if not live or room not in rooms:
            raise HTTPException(404, "Live room not found")
        state, connected = engine.voice.media(room, body.receipt, body.peer)
        if connected:
            engine.record_safety(state["session_id"], "voice_handoff", {"status": "audio_connected"}, "system")
        return {"handoff": state["handoff"]}

    @app.post("/api/staff/room/{room}/release")
    def release(room: str, body: StaffRelease, x_staff_key: str | None = Header(default=None)):
        require_staff(x_staff_key, demo)
        state = engine.voice.get(room=room)
        if state and engine.voice.disconnect(state["session_id"], body.identity):
            engine.record_safety(state["session_id"], "voice_handoff", {"status": "staff_released"}, "system")
        return {"ok": True}

    app.mount("/", StaticFiles(directory=ROOT / "static"), name="console")
    return app


def grant(room: str, identity: str, *, publish: bool = True):
    token = (api.AccessToken().with_identity(identity).with_ttl(timedelta(minutes=10))
             .with_grants(api.VideoGrants(room_join=True, room=room, can_publish=publish,
                                         can_subscribe=True, can_publish_data=False)).to_jwt())
    return {"url": os.environ["LIVEKIT_URL"], "room": room, "token": token}
