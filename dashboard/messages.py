"""Idempotent simulated patient outbox driven by the Twin clock."""
from datetime import datetime, timedelta
import json

from sqlalchemy import select, text

from journey import store


def reconcile(engine):
    now = datetime.fromisoformat(engine.twin.now())
    with engine.engine.connect() as conn:
        rows = conn.execute(select(store.journeys.c.id, store.journeys.c.state, store.journeys.c.context)
                            .where(store.journeys.c.patient_ref.is_not(None))).all()
    pending = []
    for journey_id, state, context in rows:
        appointment_id = json.loads(context).get("appointment_id")
        if not appointment_id:
            continue
        appointment = engine.twin.appointment(appointment_id)
        start = datetime.fromisoformat(appointment["start"])
        if appointment["status"] == "booked" and state in ("BOOKED", "CONFIRMED", "PREPARED"):
            pending.append((journey_id, appointment_id, start, "confirmation"))
            if now < start:
                for hours in (24, 2):
                    if start - timedelta(hours=hours) <= now:
                        pending.append((journey_id, appointment_id, start, f"reminder_{hours}h"))
        if state in ("CONSULTED", "FOLLOW_UP", "NO_SHOW"):
            pending.append((journey_id, appointment_id, start, "no_show" if state == "NO_SHOW" else "follow_up"))
    with engine.engine.begin() as conn:
        for journey_id, appointment_id, start, kind in pending:
            conn.execute(text("""INSERT INTO demo_messages (journey_id, appointment_id, visit_at, kind, sent_at)
                                 VALUES (:journey, :visit, :start, :kind, :now)
                                 ON CONFLICT DO NOTHING"""),
                         {"journey": journey_id, "visit": appointment_id, "start": start.isoformat(),
                          "kind": kind, "now": now.isoformat()})
        return [dict(r) for r in conn.execute(text(
            "SELECT * FROM demo_messages ORDER BY sent_at DESC, kind LIMIT 40")).mappings()]
