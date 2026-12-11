"""Test the console handoff endpoints with a substitute room dispatch service."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from livekit import api

from dashboard.app import build_console, mount_call_pages
from journey.api import create_app
from journey.engine import JourneyEngine
from journey.voice_state import worker_key


@pytest.mark.parametrize("provider", ("anthropic", "ollama"))
def test_console_handoff_auth_claim_bilateral_receipt_and_reclaim(tmp_path, monkeypatch, provider):
    for key, value in {
        "AGENT_PROVIDER": provider, "ANTHROPIC_API_KEY": "test" if provider == "anthropic" else "",
        "OLLAMA_API_KEY": "test" if provider == "ollama" else "", "SARVAM_API_KEY": "test",
        "LIVEKIT_URL": "wss://fake.invalid",
        "LIVEKIT_API_KEY": "test-project", "LIVEKIT_API_SECRET": "test-secret" * 5, "SAHAY_STAFF_KEY": "test-staff",
        "SAHAY_VOICE_REVIEW_TOKEN": "test-review-token",
    }.items():
        monkeypatch.setenv(key, value)

    dispatch = AsyncMock()
    delete = AsyncMock()

    class RoomService:
        def __init__(self):
            self.agent_dispatch = SimpleNamespace(create_dispatch=dispatch)
            self.room = SimpleNamespace(delete_room=delete)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    monkeypatch.setattr("dashboard.app.api.LiveKitAPI", RoomService)
    engine = JourneyEngine(f"sqlite:///{tmp_path}/voice.db")
    app = FastAPI()
    mount_call_pages(app)
    app.mount("/console", build_console(engine, demo=True, demo_codes={}))
    app.mount("/", create_app(engine))
    with TestClient(app) as http:
        root = "/console/api"
        assert http.get(root + "/config").json()["model_provider"] == provider
        patient = http.get("/").raise_for_status()
        assert patient.url.path == "/patient/"
        assert "Call Sahay" in patient.text and "Unlock dashboard" not in patient.text
        supervisor = http.get("/console/").raise_for_status()
        assert supervisor.url.path == "/supervisor/dashboard"
        assert "Unlock dashboard" in supervisor.text and 'id="call"' not in supervisor.text
        assert "Rehearsal tools" in http.get("/console/rehearsal").raise_for_status().text
        assert http.get(root + "/supervisor/board").status_code == 403
        staff_headers = {"X-Staff-Key": "test-staff"}
        monkeypatch.setenv("NVIDIA_API_KEY", "test-nvidia")
        assert http.post(root + "/voice/dialogue-nemotron").status_code == 403
        demo = http.post(root + "/voice/dialogue-nemotron", headers=staff_headers).raise_for_status().json()
        demo_request = dispatch.await_args.args[0]
        assert demo_request.agent_name == "sahay-dialogue-demo"
        demo_metadata = json.loads(demo_request.metadata)
        assert demo_metadata == {"identity": demo_metadata["identity"], "dialogue_demo": "nemotron"}
        assert not http.get(root + "/supervisor/board", headers=staff_headers).json()["incoming"]
        http.post(root + f"/voice/room/{demo['room']}/hangup", json={"receipt": demo["receipt"]}).raise_for_status()
        caller = http.post(root + "/voice/patient", headers={"Accept-Language": "kn-IN,en;q=0.9"}).raise_for_status().json()
        req = dispatch.await_args.args[0]
        metadata = json.loads(req.metadata)
        room = caller["room"]
        assert "receipt" not in metadata and metadata["phone"] is None and req.room == room
        assert req.agent_name == "sahay" and "dialogue_demo" not in metadata
        assert "voice_review" not in metadata
        assert metadata["initial_language"] == "kn"
        board_url = root + "/supervisor/board"
        assert http.get(board_url, headers=staff_headers).json()["incoming"][0]["id"] == room
        sid = http.post("/sessions", json={"channel": "voice"}).json()["session_id"]
        http.post(f"/sessions/{sid}/voice", headers={"X-Voice-Key": worker_key()}, json={
            "room": room, "identity": metadata["identity"], "receipt_hash": metadata["receipt_hash"],
        }).raise_for_status()
        board = http.get(board_url, headers=staff_headers).json()
        assert not board["incoming"]
        assert not board["calls"][0]["verified"] and board["calls"][0]["patient_id"] is None
        assert http.get(f"{root}/staff/sessions/{sid}/patient-history", headers=staff_headers).status_code == 409
        claim = f"{root}/staff/room/{room}"
        assert http.post(claim, json={"name": "Nurse A"}).status_code == 403
        assert http.post(claim, headers=staff_headers, json={"name": "Nurse A"}).status_code == 409
        monitor = claim + "/monitor"
        assert http.post(monitor).status_code == 403
        listening = http.post(monitor, headers=staff_headers).raise_for_status().json()
        permission = api.TokenVerifier("test-project", "test-secret" * 5).verify(listening["token"])
        assert permission.video.room == room and permission.video.can_subscribe and not permission.video.can_publish
        assert engine.voice.get(room=room)["handoff"] == "none"
        engine.call(sid, "transfer_to_human", {"reason": "Caller asked for staff"}, actor="sentinel")
        staff = http.post(claim, headers=staff_headers, json={"name": "Nurse A"}).raise_for_status().json()
        assert http.post(claim, headers=staff_headers, json={"name": "Nurse B"}).status_code == 409
        media = f"{root}/voice/room/{room}/media"
        assert http.post(media, json={"receipt": caller["receipt"], "peer": staff["identity"]}).json()["handoff"] == "accepted"
        assert http.post(media, json={"receipt": staff["receipt"], "peer": staff["peer"]}).json()["handoff"] == "connected"
        row = http.get(root + "/board", headers=staff_headers).json()["calls"][0]
        assert row["handoff"] == "connected" and row["staff_name"] == "Nurse A"
        assert caller["receipt"] not in json.dumps(row)
        http.post(claim + "/release", headers=staff_headers, json={"identity": staff["identity"]}).raise_for_status()
        replacement = http.post(claim, headers=staff_headers, json={"name": "Nurse B"}).raise_for_status().json()
        assert replacement["identity"] != staff["identity"]
        assert http.post(media, json={"receipt": staff["receipt"], "peer": staff["peer"]}).status_code == 409
        hangup = f"{root}/voice/room/{room}/hangup"
        assert http.post(hangup, json={"receipt": staff["receipt"]}).status_code == 403
        http.post(hangup, json={"receipt": caller["receipt"]}).raise_for_status()
        assert delete.await_args.args[0].room == room

        second = http.post(root + "/voice/patient").raise_for_status().json()
        metadata = json.loads(dispatch.await_args.args[0].metadata)
        second_sid = engine.open_session(None, "voice")["session_id"]
        engine.voice.register(second_sid, second["room"], metadata["identity"], metadata["receipt_hash"])
        manual = http.post(f"{root}/staff/room/{second['room']}", headers=staff_headers,
                           json={"name": "Nurse A", "takeover": True}).raise_for_status().json()
        assert engine.voice.get(room=second["room"])["staff_identity"] == manual["identity"]

        voice_review = {"X-Voice-Review": "test-review-token"}
        assert http.post(root + "/voice/patient", headers={"X-Voice-Review": "incorrect"}).status_code == 403
        assert http.post(root + "/voice/comparison", headers=voice_review).status_code == 403
        reviewed = http.post(root + "/voice/patient", headers=voice_review).raise_for_status().json()
        assert json.loads(dispatch.await_args.args[0].metadata)["voice_review"] is True
        assert http.post(root + "/voice/patient", headers=voice_review).status_code == 409
        http.post(root + f"/voice/room/{reviewed['room']}/hangup",
                  json={"receipt": reviewed["receipt"]}).raise_for_status()
    engine.twin.close()
    engine.engine.dispose()


def test_pinned_sarvam_plugin_has_realtime_partials():
    from voice.worker import make_recognizer

    recognizer = make_recognizer("local-test-only")
    assert recognizer.capabilities.interim_results and recognizer.capabilities.streaming


def test_macos_fallback_produces_pcm_without_provider_access():
    import asyncio
    import shutil
    import sys

    from voice.mac_tts import MacTTS

    if sys.platform != "darwin" or not shutil.which("say"):
        pytest.skip("macOS speech is unavailable")

    async def speak():
        voice = MacTTS("en-IN")
        try:
            async with voice.synthesize("Please say yes to confirm.") as stream:
                frames = [packet.frame async for packet in stream]
            assert frames and all(frame.sample_rate == 24000 and frame.num_channels == 1 for frame in frames)
        finally:
            await voice.aclose()

    asyncio.run(speak())


def test_sarvam_key_order_deduplicates_backups(monkeypatch):
    from voice.worker import sarvam_keys

    monkeypatch.setenv("SARVAM_API_KEY", "primary")
    monkeypatch.setenv("SARVAM_FALLBACK_API_KEYS", " backup-one, primary, ,backup-two ")
    assert sarvam_keys() == ("primary", "backup-one", "backup-two")
    assert sarvam_keys("isolated-probe") == ("isolated-probe",)
