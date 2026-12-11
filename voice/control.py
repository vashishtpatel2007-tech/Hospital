"""Voice worker transport controls kept outside model arguments."""
from contextvars import ContextVar

import httpx

from agent.port import HttpJourney
from journey.voice_state import worker_key
from safety.classifier import source as classifier_source
from safety.lexicon import confirms_booking as confirms_booking


class VoiceJourney(HttpJourney):
    def __init__(self, journey_url, twin_url):
        super().__init__(journey_url, twin_url)
        key = worker_key()
        if not key:
            self.close()
            raise RuntimeError("Set SAHAY_STAFF_KEY in the console and voice worker")
        self.http.headers["X-Voice-Key"] = key
        self.epoch = ContextVar("voice_epoch", default=None)
        self.current_epoch = 0
        self.on_transfer = None

    def _tool_body(self, args, actor):
        return super()._tool_body(args, actor) | {"voice_epoch": self.epoch.get()}

    def call(self, session_id, tool, args, actor="ai"):
        epoch = self.epoch.get()
        if actor == "ai" and epoch is not None and epoch != self.current_epoch:
            return {"ok": False, "tool": tool, "data": None, "error": {
                "code": "voice_interrupted", "message": "The caller started a newer turn."
            }}
        result = super().call(session_id, tool, args, actor)
        if tool == "transfer_to_human" and result.get("ok") and self.on_transfer:
            self.on_transfer()
        return result

    def register_voice(self, session, room, settings):
        return self._ok(self.http.post(f"/sessions/{session}/voice", json={
            "room": room, "identity": settings["identity"], "receipt_hash": settings["receipt_hash"],
        }))

    def signal(self, session, epoch, event, **detail):
        path = f"/sessions/{session}/voice/input"
        body = {"event": event, "epoch": epoch, **detail}
        try:
            response = self.http.post(path, json=body, timeout=3)
        except (httpx.TimeoutException, httpx.ConnectError):
            # An input signal is ordered by epoch and safe to resend. Booking writes are separate.
            response = self.http.post(path, json=body, timeout=3)
        return self._ok(response)

    def voice(self, session):
        return self._ok(self.http.get(f"/sessions/{session}/voice", timeout=3))

    def request_acoustic_nurse(self, session, evidence):
        return self._ok(self.http.post(f"/sessions/{session}/voice/acoustic-review", json={
            "breath_events": evidence.breath_events, "voiced_ms": evidence.voiced_ms,
        }))

    def request_transcript_safety(self, session, text):
        return self._ok(self.http.post(f"/sessions/{session}/voice/transcript-review", json={"text": text[:4000]}))

    def request_conversation_nurse(self, session, evidence):
        return self._ok(self.http.post(f"/sessions/{session}/voice/conversation-review", json={
            "cue": evidence.reason, "symptom_turns": evidence.symptom_turns, "help_turns": evidence.help_turns,
            "emotion_supported": evidence.emotion_supported,
        }))

    def request_classifier_nurse(self, session, label):
        return self._ok(self.http.post(f"/sessions/{session}/voice/classifier-review", json={"label": label, "source": classifier_source()}))

    def disengage(self, session, identity):
        return self._ok(self.http.post(f"/sessions/{session}/voice/disconnect",
                                        json={"identity": identity}, timeout=3))

    def step(self, epoch, events):
        token = self.epoch.set(epoch)
        try:
            return next(events, None)
        finally:
            self.epoch.reset(token)
