"""Acceptance scenarios for the demo and deterministic safety boundaries."""
import json
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.brain import Agent
from agent.port import LocalJourney
from dashboard.app import build_console
from journey.api import create_app
from journey.engine import JourneyEngine
from journey.twin_client import TwinClient
from knowledge.catalog import DEFAULT_SOURCE, PREP, lookup
from safety import lexicon
from tests.safety.test_lexicon import EMERGENCY, NORMAL, URGENT


@pytest.mark.parametrize(("utterance", "tier"), [
    *((utterance, "EMERGENCY") for utterance, _ in EMERGENCY[:12]),
    *((utterance, "URGENT") for utterance, _ in URGENT),
    *((utterance, None) for utterance in NORMAL[:12]),
])
def test_urgency_acceptance(utterance, tier):
    flag = lexicon.top_flag(utterance)
    assert (flag.tier if flag else None) == tier


@pytest.mark.parametrize(("question", "source"), [
    ("What should I bring?", "VISIT-01"),
    ("What documents do you need?", "VISIT-01"),
    ("Kaunse documents laane hain?", "VISIT-01"),
    ("क्या लाना है?", "VISIT-01"),
    ("ಏನು ತರಬೇಕು?", "VISIT-01"),
    ("I need a wheelchair.", "ACCESS-01"),
    ("Where do I check in?", "ACCESS-01"),
    ("व्हीलचेयर मिलेगी?", "ACCESS-01"),
    ("ವೀಲ್‌ಚೇರ್ ಬೇಕು", "ACCESS-01"),
    ("Insurance documents, please.", "CASHLESS-01"),
    ("Where is the cashless desk?", "CASHLESS-01"),
    ("बीमा के कागज़ क्या चाहिए?", "CASHLESS-01"),
    ("ವಿಮೆಯ ದಾಖಲೆ ಬೇಕು", "CASHLESS-01"),
    ("Ask about a policy you don't have", None),
])
def test_approved_knowledge_acceptance(question, source):
    policy = lookup(question)
    assert (policy.id if policy else None) == source


@pytest.mark.parametrize("question", [
    "Do I need fasting?", "Can I eat before my test?", "Can you give me test prep?",
    "Khali pet aana hai?", "क्या खाली पेट आना है?", "ಉಪವಾಸ ಮಾಡಬೇಕೇ?",
])
def test_no_unapproved_test_prep(question):
    assert PREP.search(question)


@pytest.fixture(scope="module")
def console(twin_server, tmp_path_factory):
    folder = tmp_path_factory.mktemp("console")
    with httpx.Client(base_url=twin_server) as twin:
        twin.post("/admin/reset").raise_for_status()
        codes = {}
        engine = JourneyEngine(f"sqlite:///{folder}/journey.db", TwinClient(twin_server),
                               otp_sender=lambda phone, code, _: codes.__setitem__(phone, code))
        with TestClient(build_console(engine, demo=True, demo_codes=codes)) as client:
            yield client, twin, engine
        engine.twin.close()
        engine.engine.dispose()


def advance_rehearsal(client, scenario):
    current = client.post(f"/api/rehearsal/{scenario}").json()
    session = current["session"]
    states = []
    for _ in range(10):
        if not current["suggestion"]:
            break
        response = client.post(f"/api/rehearsal/{session}/turn", json={"text": current["suggestion"]})
        response.raise_for_status()
        current = response.json()
        states.append(current["state"])
    else:
        pytest.fail("Rehearsal did not complete")
    row = next(call for call in client.get("/api/board").json()["calls"] if call["id"] == session)
    return current, states, row


def test_new_patient_booking_and_simulated_outbox(console):
    client, twin, _ = console
    final, states, row = advance_rehearsal(client, "new")
    assert {"REGISTERING", "SLOT_HELD", "BOOKED"} <= set(states)
    assert final["source"].startswith("VISIT-01")
    first = client.get("/api/messages").json()
    assert any(msg["kind"] == "confirmation" and msg["journey_id"] == row["journey"] for msg in first)
    assert client.get("/api/messages").json() == first
    assert client.get(f"/api/audit/{row['journey']}").json()["chain"]["ok"]
    client.delete(f"/api/rehearsal/{row['id']}").raise_for_status()


def test_returning_patient_reschedules_and_gets_preparation(console):
    client, twin, _ = console
    url = "/patients/P-1001/appointments"
    before = {row["id"]: row["start"] for row in twin.get(url).json() if row["status"] == "booked"}
    final, states, row = advance_rehearsal(client, "returning")
    after = {row["id"]: row["start"] for row in twin.get(url).json() if row["status"] == "booked"}
    assert before.keys() == after.keys() and before != after
    assert final["state"] == "BOOKED" and "VISIT-01" in final["source"]
    assert client.get(f"/api/audit/{row['journey']}").json()["chain"]["ok"]
    client.delete(f"/api/rehearsal/{row['id']}").raise_for_status()


def test_urgent_handoff_and_staff_audit(console):
    client, _, _ = console
    final, _, row = advance_rehearsal(client, "urgent")
    assert final["urgency"] == "EMERGENCY" and "108" in final["text"]
    tasks = [t for t in client.get("/api/board").json()["tasks"] if t["journey_id"] == row["journey"]]
    assert {t["kind"] for t in tasks} == {"escalation", "transfer"}
    client.post(f"/api/staff/{row['journey']}/resolve", json={"note": "Supervisor reviewed"}).raise_for_status()
    assert client.get(f"/api/audit/{row['journey']}").json()["chain"]["ok"]
    client.delete(f"/api/rehearsal/{row['id']}").raise_for_status()


@pytest.mark.parametrize("label", ["URGENT", "EMERGENCY"])
def test_classifier_routes_ambiguous_distress_without_booking(console, monkeypatch, label):
    _, _, engine = console
    monkeypatch.setattr("agent.brain.classifier.assess", lambda text, names: label)
    agent = Agent(LocalJourney(engine), phone=None, trace_dir=None, classify_urgency=True)
    agent.start()
    turn = agent.turn("I don't feel right and need help soon.")
    assert {tool.name for tool in turn.tools} == {"escalate", "transfer_to_human"}
    assert agent.journey["urgency"] == "URGENT"
    assert all("108" not in say.text for say in turn.says)


def test_conversation_worsening_reaches_journey_engine(console, monkeypatch):
    from journey.voice_state import worker_key
    from safety.conversation import ConversationSafety

    _, _, engine = console
    client = TestClient(create_app(engine))
    monkeypatch.setenv("SAHAY_STAFF_KEY", "supervisor-test-secret")
    session = engine.open_session(None, "voice")
    sid, journey = session["session_id"], session["journey_id"]
    engine.voice.register(sid, "test-room-" + sid, "caller-test", "0" * 64)
    conversation = ConversationSafety()
    assert conversation.observe("I felt a little dizzy earlier today.") is None
    evidence = conversation.observe("Now it is getting worse.")
    url = f"/sessions/{sid}/voice/conversation-review"
    body = {"cue": evidence.reason, "symptom_turns": evidence.symptom_turns,
            "help_turns": evidence.help_turns, "emotion_supported": evidence.emotion_supported}
    assert client.post(url, json=body).status_code == 403
    headers = {"X-Voice-Key": worker_key()}
    assert client.post(url, json=body, headers=headers).json() == {"requested": True}
    assert client.post(url, json=body, headers=headers).json() == {"requested": False}
    assert engine.voice.get(session_id=sid)["handoff"] == "requested"
    assert engine.journey(journey)["urgency"] == 2
    assert any(event["payload"].get("cue") == "reported_worsening" for event in engine.events(journey))


def test_transcript_red_flag_upgrades_a_conversation_handoff(console, monkeypatch):
    from journey.voice_state import worker_key
    from journey.engine import Urgency

    _, _, engine = console
    client = TestClient(create_app(engine))
    monkeypatch.setenv("SAHAY_STAFF_KEY", "supervisor-test-secret")
    session = engine.open_session(None, "voice")
    sid, journey = session["session_id"], session["journey_id"]
    engine.voice.register(sid, "test-room-" + sid, "caller-test", "0" * 64)
    review = f"/sessions/{sid}/voice/transcript-review"
    headers = {"X-Voice-Key": worker_key()}
    assert client.post(review, headers=headers, json={"text": "I want an appointment."}).json() == {
        "matched": False, "queued": False,
    }
    assert engine.request_classifier_nurse(sid, "EMERGENCY")["requested"]
    assert engine.journey(journey)["urgency"] == Urgency.URGENT
    for _ in range(2):
        result = client.post(review, headers=headers, json={"text": "I can't breathe."}).json()
        assert result == {"matched": True, "queued": True}
    assert engine.journey(journey)["urgency"] == Urgency.EMERGENCY
    assert len([task for task in engine.tasks(journey) if task["kind"] == "transfer"]) == 2


def test_supervisor_key_controls_workflow_access(console, monkeypatch):
    client, _, _ = console
    monkeypatch.setenv("SAHAY_STAFF_KEY", "supervisor-test-secret")
    assert client.get("/api/board").status_code == 403
    assert client.get("/api/board", headers={"X-Staff-Key": "supervisor-test-secret"}).status_code == 200


def test_patient_history_respects_verification_and_account_scope(console, monkeypatch):
    client, twin, engine = console
    monkeypatch.setenv("SAHAY_STAFF_KEY", "supervisor-test-secret")
    headers = {"X-Staff-Key": "supervisor-test-secret"}
    session = engine.open_session("+919845012345", "voice")["session_id"]
    url = f"/api/staff/sessions/{session}/patient-history"
    assert client.get(url).status_code == 403
    assert client.get(url, headers=headers).status_code == 409
    assert not engine.call(session, "get_visit_history")["ok"]

    dob = twin.get("/patients/P-1001").json()["birthDate"]
    assert engine.call(session, "verify_identity", {"name": "Ramesh Sharma", "birth_date": dob})["ok"]
    assert not engine.call(session, "get_visit_history")["ok"]
    response = client.get(url, headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    history = response.json()
    assert history["patient"]["id"] == "P-1001"
    assert history["visits"]["items"][0]["status"] == "fulfilled"
    assert all(row["subject"]["id"] == "P-1001" for row in history["reports"]["items"] + history["invoices"]["items"])
    assert all(row["patient_id"] == "P-1001" for row in history["encounters"]["items"])

    codes = []
    monkeypatch.setattr(engine, "_otp_sender", lambda _phone, code, _purpose: codes.append(code))
    assert engine.call(session, "send_otp")["ok"]
    assert engine.call(session, "check_otp", {"code": codes[0]})["ok"]
    visits = engine.call(session, "get_visit_history")
    assert visits["ok"] and set(visits["data"]) == {"items", "has_more"}
    assert "summary" not in visits["data"]["items"][0]
    audit_journey = engine.session_snapshot(session)["journey"]["id"]
    assert any(e["type"] == "staff_patient_history_access" for e in engine.events(audit_journey))
    engine.call(session, "end_call", {"summary": "history test finished"})
    assert client.get(url, headers=headers).status_code == 409


def test_policy_edits_reach_an_active_session(console, monkeypatch, tmp_path):
    client, _, engine = console
    source = tmp_path / "hospital.yaml"
    original = DEFAULT_SOURCE.read_text()
    source.write_text(original)
    monkeypatch.setenv("SAHAY_POLICY_FILE", str(source))
    agent = Agent(LocalJourney(engine), phone=None, language="en", trace_dir=None)
    agent.start()
    question = "What paperwork should I carry?"
    before = agent.turn(question)
    source.write_text(original.replace("Please bring your photo ID", "Please bring your photo ID and appointment letter"))
    after = agent.turn(question)
    assert "appointment letter" not in before.text and "appointment letter" in after.text
    assert before.safety[0].detail["revision"] != after.safety[0].detail["revision"]
    assert any("appointment letter" in row["text"] for row in client.get("/api/policies").json())
    agent.hangup()


def test_outage_surfaces_a_callback_and_restore_switch(console):
    client, _, _ = console
    start = client.post("/api/rehearsal/returning").json()
    turn = f"/api/rehearsal/{start['session']}/turn"
    client.post("/api/chaos/true").raise_for_status()
    try:
        reply = client.post(turn, json={"text": start["suggestion"]}).json()
        assert "unavailable" in reply["text"]
        assert any(task["kind"] == "callback" for task in client.get("/api/board").json()["tasks"])
    finally:
        client.post("/api/chaos/false").raise_for_status()
        client.delete(f"/api/rehearsal/{start['session']}").raise_for_status()


def test_follow_up_and_reminders_use_demo_clock(console):
    client, twin, engine = console
    _, _, journey = advance_rehearsal(client, "returning")
    client.delete(f"/api/rehearsal/{journey['id']}").raise_for_status()
    context = json.loads(engine.journey(journey["journey"])["context"])
    appointment_id = context["appointment_id"]
    start = engine.twin.appointment(appointment_id)["start"]
    appointment = {"appointment_id": appointment_id, "visit_at": start}
    now = datetime.fromisoformat(twin.get("/health").json()["now"])
    visit = datetime.fromisoformat(appointment["visit_at"])
    reminder_window = visit - timedelta(hours=18)
    twin.post("/admin/clock", json={"advance_minutes": (reminder_window - now).total_seconds() / 60}).raise_for_status()
    try:
        items = client.get("/api/messages").json()
        assert sum(m["kind"] == "reminder_24h" and m["journey_id"] == journey["journey"] for m in items) == 1
        assert client.get("/api/messages").json() == items
        twin.post("/admin/clock", json={"advance_minutes": 18 * 60}).raise_for_status()
        path = f"/api/staff/{journey['journey']}/advance/"
        for state in ("PREPARED", "ARRIVED", "IN_QUEUE", "CONSULTED", "FOLLOW_UP"):
            result = client.post(path + state, json={"note": "Rehearse the patient journey"})
            assert result.status_code == 200, result.text
            assert result.json()["state"] == state
        assert engine.twin.appointment(appointment["appointment_id"])["status"] == "arrived"
        assert any(m["kind"] == "follow_up" and m["journey_id"] == journey["journey"]
                   for m in client.get("/api/messages").json())
    finally:
        twin.post("/admin/clock", json={"reset": True}).raise_for_status()
