"""Durable voice control. A DB transaction orders speech revisions and booking dispatch."""
from datetime import timedelta
from hashlib import sha256
import hmac
import os

from sqlalchemy import insert, select, update

from .store import sessions, voice_calls


class VoiceConflict(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def receipt_hash(receipt: str) -> str:
    return sha256(receipt.encode()).hexdigest()


def worker_key() -> str | None:
    key = os.getenv("SAHAY_STAFF_KEY")
    return hmac.digest(key.encode(), b"sahay-voice-worker-v1", "sha256").hex() if key else None


HANDOFF_ONLY = {"escalate", "transfer_to_human", "create_callback", "end_call"}


class VoiceState:
    def __init__(self, db, now):
        self.db = db
        self.now = now

    def _row(self, conn, key, value):
        return conn.execute(select(voice_calls).where(key == value).with_for_update()).mappings().first()

    def _save(self, conn, row, **fields):
        conn.execute(update(voice_calls).where(voice_calls.c.session_id == row["session_id"]).values(**fields))
        return dict(row) | fields

    def get(self, *, session_id=None, room=None):
        key, value = (voice_calls.c.room, room) if room else (voice_calls.c.session_id, session_id)
        with self.db.connect() as conn:
            row = conn.execute(select(voice_calls).where(key == value)).mappings().first()
        return dict(row) if row else None

    def register(self, session_id, room, identity, caller_receipt_hash):
        with self.db.begin() as conn:
            session = conn.execute(select(sessions.c.channel).where(sessions.c.id == session_id)).scalar()
            if session != "voice":
                raise VoiceConflict("invalid_session", "A live voice session is required.")
            conn.execute(insert(voice_calls).values(
                session_id=session_id, room=room, caller_identity=identity, caller_receipt_hash=caller_receipt_hash,
                epoch=0, phase="idle", review=False, handoff="none", caller_heard=False, staff_heard=False,
            ))

    def input(self, session_id, epoch, event, *, hold_id=None, confirmed=False):
        with self.db.begin() as conn:
            row = self._row(conn, voice_calls.c.session_id, session_id)
            if not row:
                raise VoiceConflict("invalid_session", "The voice session is unavailable.")
            if event == "start" and epoch > row["epoch"]:
                return self._save(conn, row, epoch=epoch, phase="listening", review=False, confirmed_hold=None)
            if epoch != row["epoch"]:
                return row
            if event == "review" and row["phase"] in ("listening", "ready"):
                return self._save(conn, row, review=True, confirmed_hold=None, readback_hold=None)
            if event == "complete" and row["phase"] == "listening":
                readback = row["readback_hold"] if (
                    confirmed and not row["review"] and row["readback_epoch"] == epoch - 1 and
                    row["readback_expires"] and row["readback_expires"] > self.now()
                ) else None
                return self._save(conn, row, phase="ready", confirmed_hold=readback, readback_hold=None)
            if (event == "readback" and row["phase"] == "ready" and not row["review"] and hold_id
                    and row["handoff"] == "none"):
                return self._save(conn, row, readback_epoch=epoch, readback_hold=hold_id,
                                  readback_expires=self.now() + timedelta(seconds=120))
            return row

    def check_tool(self, session_id, epoch, tool):
        row = self.get(session_id=session_id)
        if row and tool not in HANDOFF_ONLY and (
            epoch != row["epoch"] or row["phase"] != "ready" or row["review"] or row["handoff"] != "none"
        ):
            raise VoiceConflict("voice_interrupted", "This voice turn changed. Wait for a fresh, completed caller turn.")

    def dispatch_booking(self, session_id, epoch, hold_id):
        with self.db.begin() as conn:
            row = self._row(conn, voice_calls.c.session_id, session_id)
            if not row:
                return False
            if epoch != row["epoch"] or row["phase"] != "ready" or row["review"] or row["handoff"] != "none":
                raise VoiceConflict("voice_interrupted", "The caller interrupted before booking was dispatched.")
            if row["confirmed_hold"] != hold_id:
                raise VoiceConflict("confirmation_required", "Read the held appointment back and ask for a fresh yes.")
            if row["write_status"] in ("dispatching", "unknown"):
                raise VoiceConflict("booking_pending", "The previous booking outcome needs to be checked by staff.")
            self._save(conn, row, confirmed_hold=None, write_status="dispatching", write_ref=hold_id)
            return True

    def booking_result(self, session_id, hold_id, status):
        with self.db.begin() as conn:
            conn.execute(update(voice_calls).where(voice_calls.c.session_id == session_id,
                         voice_calls.c.write_ref == hold_id, voice_calls.c.write_status == "dispatching")
                         .values(write_status=status))

    def request(self, session_id):
        with self.db.begin() as conn:
            row = self._row(conn, voice_calls.c.session_id, session_id)
            if not row or row["handoff"] != "none":
                return False
            active = conn.execute(select(sessions.c.id).where(
                sessions.c.id == session_id, sessions.c.ended_at.is_(None))).scalar()
            if not active:
                return False
            self._save(conn, row, handoff="requested", confirmed_hold=None, readback_hold=None)
            return True

    def claim(self, room, identity, name, staff_receipt_hash, *, takeover=False):
        with self.db.begin() as conn:
            row = self._row(conn, voice_calls.c.room, room)
            active = row and conn.execute(select(sessions.c.id).where(
                sessions.c.id == row["session_id"], sessions.c.ended_at.is_(None))).scalar()
            available = ("none", "requested", "disconnected") if takeover else ("requested", "disconnected")
            if not active or row["handoff"] not in available:
                raise VoiceConflict("handoff_unavailable", "This handoff is unavailable or already claimed.")
            return self._save(conn, row, handoff="accepted", staff_identity=identity, staff_name=name,
                              staff_receipt_hash=staff_receipt_hash, caller_heard=False, staff_heard=False,
                              confirmed_hold=None, readback_hold=None)

    def media(self, room, receipt, peer):
        """Require each browser to report playback of the other participant's track."""
        hashed = receipt_hash(receipt)
        with self.db.begin() as conn:
            row = self._row(conn, voice_calls.c.room, room)
            if not row or row["handoff"] not in ("accepted", "connected"):
                raise VoiceConflict("handoff_unavailable", "There is no accepted staff connection.")
            if not conn.execute(select(sessions.c.id).where(
                    sessions.c.id == row["session_id"], sessions.c.ended_at.is_(None))).scalar():
                raise VoiceConflict("handoff_unavailable", "This call has ended.")
            caller = hmac.compare_digest(hashed, row["caller_receipt_hash"]) and peer == row["staff_identity"]
            staff = hmac.compare_digest(hashed, row["staff_receipt_hash"]) and peer == row["caller_identity"]
            if not caller and not staff:
                raise VoiceConflict("receipt_refused", "Media receipt does not belong to this handoff.")
            both = (row["caller_heard"] or caller) and (row["staff_heard"] or staff)
            return self._save(conn, row, caller_heard=row["caller_heard"] or caller,
                              staff_heard=row["staff_heard"] or staff,
                              handoff="connected" if both else "accepted"), both and row["handoff"] != "connected"

    def disconnect(self, session_id, identity):
        with self.db.begin() as conn:
            row = self._row(conn, voice_calls.c.session_id, session_id)
            if not row or row["staff_identity"] != identity or row["handoff"] not in ("accepted", "connected"):
                return False
            self._save(conn, row, handoff="disconnected", staff_identity=None, staff_receipt_hash=None,
                       caller_heard=False, staff_heard=False)
            return True
