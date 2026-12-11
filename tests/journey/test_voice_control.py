"""Exercise interruption across the actual Journey HTTP and Twin write boundary."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from journey.api import create_app
from journey.twin_client import TwinUnavailable
from journey.voice_state import VoiceConflict, receipt_hash, worker_key
from agent.brain import Agent, Say, ToolUse
from agent.port import LocalJourney
from tests.journey.conftest import RAMESH, dob, held_slot, verified_session
from voice.control import confirms_booking, VoiceJourney


@pytest.fixture
def voice(eng, twin_admin, monkeypatch):
    monkeypatch.setenv("SAHAY_STAFF_KEY", "test-supervisor")
    sid = verified_session(eng, twin_admin, RAMESH)
    hold_id = held_slot(eng, sid)["data"]["hold_id"]
    room, caller = f"sahay-{uuid4().hex}", f"caller-{uuid4().hex}"
    caller_receipt = "caller-receipt-for-test-" + uuid4().hex
    with TestClient(create_app(eng)) as http:
        headers = {"X-Voice-Key": worker_key()}
        assert http.post(f"/sessions/{sid}/voice", json={
            "room": room, "identity": caller, "receipt_hash": receipt_hash(caller_receipt),
        }).status_code == 403
        http.post(f"/sessions/{sid}/voice", headers=headers, json={
            "room": room, "identity": caller, "receipt_hash": receipt_hash(caller_receipt),
        }).raise_for_status()

        def signal(epoch, event, **extra):
            r = http.post(f"/sessions/{sid}/voice/input", headers=headers,
                          json={"epoch": epoch, "event": event, **extra})
            return r.raise_for_status().json()

        def book(epoch):
            return http.post(f"/sessions/{sid}/tools/book_appointment", headers=headers,
                             json={"voice_epoch": epoch, "args": {"patient_confirmed": True}}).raise_for_status().json()

        yield sid, hold_id, room, caller, caller_receipt, signal, book


def confirmed(signal, hold_id):
    signal(1, "start")
    signal(1, "complete")
    signal(1, "readback", hold_id=hold_id)
    signal(2, "start")
    assert signal(2, "complete", confirmed=True)["confirmed"]


def test_voice_booking_needs_played_readback_on_prior_turn(voice):
    _, hold, _, _, _, signal, book = voice
    signal(1, "start")
    signal(1, "complete", confirmed=True)
    assert book(1)["error"]["code"] == "confirmation_required"
    signal(1, "readback", hold_id=hold)
    assert book(1)["error"]["code"] == "confirmation_required"
    signal(2, "start")
    assert signal(2, "complete", confirmed=True)["confirmed"]
    assert book(2)["ok"]


def test_live_voice_shortcuts_use_twin_and_require_completed_readback(eng, twin_admin, monkeypatch):
    monkeypatch.setenv("SAHAY_STAFF_KEY", "test-supervisor")
    monkeypatch.setenv("AGENT_PROVIDER", "workflow")
    port = VoiceJourney("http://testserver", eng.twin.base_url)
    port.close()
    with TestClient(create_app(eng), headers={"X-Voice-Key": worker_key()}) as http:
        port.http = http
        brain = Agent(port, phone=RAMESH["phone"], language="en", live_voice=True, client=object(), trace_dir=None)
        brain.start()
        sid = brain.session_id
        port.register_voice(sid, f"sahay-{uuid4().hex}", {
            "identity": f"caller-{uuid4().hex}", "receipt_hash": receipt_hash(uuid4().hex),
        })

        def event(name, **args):
            return port.signal(sid, port.current_epoch, name, **args)

        def start(utterance):
            port.current_epoch += 1
            event("start")
            return event("complete", confirmed=confirms_booking(utterance))["confirmed"]

        def speak(utterance):
            confirmed = start(utterance)
            response = brain.respond(utterance, booking_confirmed=confirmed)
            return list(iter(lambda: port.step(port.current_epoch, response), None))

        def setup(tool, args):
            body = {"args": args, "voice_epoch": port.current_epoch}
            result = http.post(f"/sessions/{sid}/tools/{tool}", json=body).raise_for_status().json()
            assert result["ok"], result
            return result["data"]

        events = speak("Which floor is cardiology on?")
        assert [use.name for use in events if isinstance(use, ToolUse)] == ["list_departments"]
        assert any("2nd floor, Block B" in say.text for say in events if isinstance(say, Say))
        events = speak("I want to book an appointment.")
        assert [say.text for say in events if isinstance(say, Say)] == [
            "Have you been to our hospital before?",
        ]
        assert not any(isinstance(use, ToolUse) for use in events)
        events = speak("Can you find a woman doctor in General Medicine?")
        lookup = next(use for use in events if isinstance(use, ToolUse))
        assert lookup.ok and lookup.name == "find_doctors" and lookup.data["doctors"]
        assert all(doctor["gender"] == "female" for doctor in lookup.data["doctors"])
        assert any(lookup.data["doctors"][0]["name"] in say.text for say in events if isinstance(say, Say))
        setup("verify_identity", {"name": RAMESH["name"], "birth_date": dob(twin_admin, RAMESH["ref"])})
        setup("start_booking", {"reason": "routine check-up", "department_id": "GENM"})
        available = setup("get_slots", {"part_of_day": "morning"})["slots"][-1]
        target = datetime.fromisoformat(available["start"])
        monkeypatch.setattr(port.clock, "now", lambda: target - timedelta(days=1))
        events = speak("Tomorrow morning")
        offer = next(say.text for say in events if isinstance(say, Say))
        assert "Option 3" not in offer and len(brain.offered_slots) <= 2
        first_slot = brain.offered_slots[0]
        assert first_slot["doctor"] in offer
        if len({slot["start"] for slot in brain.offered_slots}) == len(brain.offered_slots):
            time = datetime.fromisoformat(first_slot["start"]).strftime("%I:%M %p").lstrip("0")
            events = speak(f"I’ll take {time}.")
        else:
            events = speak("Option one")
        hold = next(use for use in events if isinstance(use, ToolUse) and use.name == "hold_slot")
        assert hold.ok
        events = speak("yes")
        assert not any(isinstance(use, ToolUse) for use in events)
        assert any(say.kind == "booking_readback" for say in events if isinstance(say, Say))
        assert eng.voice.get(session_id=sid)["write_status"] is None
        event("readback", hold_id=hold.data["hold_id"])
        events = speak("yes")
        booked = next(use for use in events if isinstance(use, ToolUse) and use.name == "book_appointment")
        assert booked.ok
        assert twin_admin.get(f"/appointments/{booked.data['appointment_id']}").json()["status"] == "booked"
        for request in ("Can you arrange a translator?", "Are any translators free today?"):
            actions = [use.name for use in speak(request) if isinstance(use, ToolUse)]
            assert actions == (["transfer_to_human"] if request.startswith("Can") else [])


@pytest.mark.parametrize(("opening", "expected"), [
    ("I want to book an appointment.", "Have you been to our hospital before?"),
    ("Then I wanted one appointment.", "Have you been to our hospital before?"),
    ("I wanted an appointment.", "Have you been to our hospital before?"),
    ("Hello? Can you hear me? I wanted an appointment.", "Have you been to our hospital before?"),
    ("I need to see a doctor.", "Have you been to our hospital before?"),
    ("Hey, can you book me an appointment?", "Have you been to our hospital before?"),
    ("Can I get an appointment, please?", "Have you been to our hospital before?"),
    ("Mujhe appointment book karna hai.", "पहले भी"),
    ("मुझे एक appointment book करनी है।", "पहले भी"),
    ("ನನಗೆ ಅಪಾಯಿಂಟ್ಮೆಂಟ್ ಬೇಕು", "ಮೊದಲು"),
])
def test_booking_opening_starts_intake_in_workflow_mode(eng, monkeypatch, opening, expected):
    monkeypatch.setenv("AGENT_PROVIDER", "workflow")
    agent = Agent(LocalJourney(eng), phone=None, language="en", live_voice=True, trace_dir=None)
    agent.start()
    opening_reply = agent.turn(opening)
    assert expected in opening_reply.text
    assert not opening_reply.tools
    assert agent.booking_intake.step == "patient_status"

    next_reply = agent.turn("No, I haven't visited before.")
    assert "full name" in next_reply.text
    assert not next_reply.tools
    assert agent.booking_intake.step == "registration_name"

    unclear = agent.turn("Asha")
    assert "full name" in unclear.text
    assert not unclear.tools
    handoff = agent.turn("Can I speak to a person?")
    assert [tool.name for tool in handoff.tools] == ["transfer_to_human"]


def test_routine_voice_confusion_keeps_booking_and_waits_for_an_explicit_staff_request(eng, monkeypatch):
    monkeypatch.setenv("AGENT_PROVIDER", "workflow")
    agent = Agent(LocalJourney(eng), phone=None, language="en", live_voice=True, trace_dir=None)
    agent.start()

    reply = agent.turn("Could you help me out?")
    assert "What would you like help with?" in reply.text
    assert not reply.tools
    reply = agent.turn("Can you move my appointment?")
    assert "The front desk can help" in reply.text
    assert not reply.tools

    agent.turn("I wanted an appointment.")
    agent.turn("No, first time.")
    reply = agent.turn("Are you there?")
    assert "I can hear you" in reply.text and "full name" in reply.text
    assert agent.booking_intake.step == "registration_name"
    assert agent.booking_intake.name is None
    assert not reply.tools

    handoff = agent.turn("Can I speak to staff?")
    assert [tool.name for tool in handoff.tools] == ["transfer_to_human"]


@pytest.mark.parametrize("answer", ["male", "Mail.", "I'm a male. Male.", "मेल।", "पुरुष हूँ।"])
def test_spoken_gender_accepts_common_answers_and_sarvam_spellings(answer):
    from agent.voice_booking import registration_gender

    assert registration_gender(answer) == "male"
    assert registration_gender("Male or female?") is None
    assert registration_gender("Send me a mail") is None


def test_language_switch_keeps_intake_and_repairs_unclear_gender(eng, monkeypatch):
    monkeypatch.setenv("AGENT_PROVIDER", "workflow")
    agent = Agent(LocalJourney(eng), phone=None, language="en", live_voice=True, trace_dir=None)
    agent.start()
    agent.turn("I need to book an appointment. This is my first visit.")
    hindi = agent.turn("Can you please switch to Hindi?")
    assert agent.lang == "hi" and "पूरा नाम" in hindi.text
    agent.turn("मेरा नाम अमित वर्मा है।")
    assert agent.booking_intake.name == "अमित वर्मा"
    assert agent.booking_intake.step == "registration_dob"
    agent.turn("५ जून १९९१।")
    assert agent.booking_intake.draft["birth_date"] == "1991-06-05"
    assert agent.booking_intake.step == "gender"
    assert "लिंग" in agent.turn("Are you there?").text
    assert agent.lang == "hi"
    english = agent.turn("Please switch back to English.")
    assert agent.lang == "en" and "gender" in english.text
    assert "I missed that" in agent.turn("What did you say?").text
    assert "say staff" in agent.turn("Could you repeat that?").text
    assert agent.booking_intake.step == "gender"
    reply = agent.turn("Male. I am male.")
    assert "mobile number" in reply.text
    assert agent.booking_intake.draft["gender"] == "male"
    assert agent.booking_intake.step == "phone"
    assert not reply.tools



def test_voice_booking_saves_a_day_given_before_the_department(eng, twin_admin, monkeypatch):
    monkeypatch.setenv("AGENT_PROVIDER", "workflow")
    port = LocalJourney(eng)
    start = datetime.fromisoformat(eng.twin.slots(department_id="GENM", part_of_day="morning")[0]["start"])
    monkeypatch.setattr(port.clock, "now", lambda: start - timedelta(days=1))
    agent = Agent(port, phone=RAMESH["phone"], language="en", live_voice=True, trace_dir=None)
    agent.start()

    assert "check tomorrow" in agent.turn("I wanted an appointment tomorrow.").text
    assert "tomorrow morning" in agent.turn("Actually, I prefer morning.").text
    agent.turn("Yes, I've been here before.")
    agent.turn(RAMESH["name"])
    verified = agent.turn(dob(twin_admin, RAMESH["ref"]))
    assert [tool.name for tool in verified.tools] == ["verify_identity"]
    assert ("department" in verified.text)
    slots = agent.turn("General Medicine.")
    assert [tool.name for tool in slots.tools] == ["start_booking", "get_slots"]
    assert slots.tools[-1].args["part_of_day"] == "morning"
    assert slots.tools[-1].args["date_from"] == start.date().isoformat()



def test_interruption_wins_against_authorization_waiting_to_dispatch(voice, eng, monkeypatch):
    sid, hold, _, _, _, signal, book = voice
    confirmed(signal, hold)
    reached, resume = Event(), Event()
    original = eng.voice.dispatch_booking

    def delayed(*args):
        reached.set()
        assert resume.wait(6)
        return original(*args)

    monkeypatch.setattr(eng.voice, "dispatch_booking", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(book, 2)
        try:
            assert reached.wait(5)
            signal(3, "start")
            signal(3, "review")
        finally:
            resume.set()
        assert attempt.result(timeout=6)["error"]["code"] == "voice_interrupted"
    assert eng.voice.get(session_id=sid)["write_status"] is None
    signal(3, "complete")
    signal(4, "start")
    assert not signal(4, "complete", confirmed=True)["confirmed"]
    assert book(4)["error"]["code"] == "confirmation_required"


def test_acoustic_review_is_authenticated_idempotent_and_nurse_only(voice, eng):
    sid, hold, _, _, _, signal, book = voice
    confirmed(signal, hold)
    path = f"/sessions/{sid}/voice/acoustic-review"
    evidence = {"breath_events": 2, "voiced_ms": 1120}
    with TestClient(create_app(eng)) as http:
        assert http.post(path, json=evidence).status_code == 403
        headers = {"X-Voice-Key": worker_key()}
        assert http.post(path, headers=headers, json=evidence).raise_for_status().json()["requested"]
        assert not http.post(path, headers=headers, json=evidence).raise_for_status().json()["requested"]
    assert eng.voice.get(session_id=sid)["handoff"] == "requested"
    assert book(2)["error"]["code"] in {"voice_interrupted", "escalated_frozen"}
    journey_id = eng.session(sid)["journey_id"]
    events = eng.events(journey_id)
    escalations = [event for event in events if event["type"] == "escalated"]
    assert len(escalations) == 1
    assert escalations[0]["payload"]["urgency"] == "URGENT"
    transfers = [task for task in eng.tasks(journey_id) if task["kind"] == "transfer"]
    assert len(transfers) == 1 and json.loads(transfers[0]["data"])["desk"] == "nurse"


def test_new_speech_cannot_undo_a_booking_already_dispatched(voice, eng, monkeypatch):
    sid, hold, _, _, _, signal, book = voice
    confirmed(signal, hold)
    reached, resume = Event(), Event()
    original = eng.twin.book

    def delayed(*args):
        reached.set()
        assert resume.wait(6)
        return original(*args)

    monkeypatch.setattr(eng.twin, "book", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(book, 2)
        try:
            assert reached.wait(5)
            signal(3, "start")
            assert eng.voice.get(session_id=sid)["write_status"] == "dispatching"
        finally:
            resume.set()
        assert attempt.result(timeout=6)["ok"]
    assert eng.voice.get(session_id=sid)["write_status"] == "committed"


def test_timeout_records_unknown_and_blocks_retry(voice, eng, monkeypatch):
    sid, hold, _, _, _, signal, book = voice
    confirmed(signal, hold)
    writes = []

    def timeout(*_):
        writes.append(1)
        raise TwinUnavailable("simulated timeout after dispatch")

    monkeypatch.setattr(eng.twin, "book", timeout)
    assert book(2)["error"]["code"] == "system_unavailable"
    assert eng.voice.get(session_id=sid)["write_status"] == "unknown"
    signal(2, "readback", hold_id=hold)
    signal(3, "start")
    signal(3, "complete", confirmed=True)
    assert book(3)["error"]["code"] == "booking_pending"
    assert writes == [1]


def test_staff_acceptance_freezes_booking_and_waits_for_both_audio_receipts(voice, eng):
    sid, hold, room, caller, caller_receipt, signal, book = voice
    confirmed(signal, hold)
    eng.call(sid, "transfer_to_human", {"reason": "Caller asks for staff"}, actor="sentinel")
    staff, staff_receipt = f"staff-{uuid4().hex}", uuid4().hex
    assert eng.voice.claim(room, staff, "Nurse A", receipt_hash(staff_receipt))["handoff"] == "accepted"
    with pytest.raises(VoiceConflict):
        eng.voice.claim(room, f"staff-{uuid4().hex}", "Nurse B", receipt_hash("other"))
    assert book(2)["error"]["code"] == "voice_interrupted"
    with pytest.raises(VoiceConflict):
        eng.voice.media(room, staff_receipt, staff)
    assert eng.voice.media(room, caller_receipt, staff)[0]["handoff"] == "accepted"
    state, connected = eng.voice.media(room, staff_receipt, caller)
    assert state["handoff"] == "connected" and connected
    assert not eng.voice.media(room, staff_receipt, caller)[1]
    assert eng.voice.disconnect(sid, staff)
    assert eng.voice.get(session_id=sid)["handoff"] == "disconnected"
    assert book(2)["error"]["code"] == "voice_interrupted"


@pytest.mark.parametrize("text", ("Yes, please.", "Haan ji", "हाँ", "ಹೌದು"))
def test_exact_voice_confirmation(text):
    assert confirms_booking(text)


@pytest.mark.parametrize("text", ("Yes, Thursday", "Yes, but wait", "Yes?", "I said yes earlier", "no"))
def test_voice_confirmation_refuses_qualifiers(text):
    assert not confirms_booking(text)


def test_older_model_generation_refuses_locally(monkeypatch):
    monkeypatch.setenv("SAHAY_STAFF_KEY", "test-supervisor")
    port = VoiceJourney("http://localhost:9", None)
    try:
        port.current_epoch = 3
        epoch = port.epoch.set(2)
        try:
            result = port.call("session", "book_appointment", {"patient_confirmed": True})
            assert result["error"]["code"] == "voice_interrupted"
        finally:
            port.epoch.reset(epoch)
    finally:
        port.close()


def test_registration_correction_keeps_other_fields_and_replaces_confirmation():
    from agent.voice_booking import VoiceBooking

    intake = VoiceBooking()

    def speak(text):
        return intake.next(text, "CONTACT", phone=None, language="en")

    speak("I'd like to book an appointment. This is my first time.")
    reply = speak("My name is Asha Kamath and my date of birth is 5 June 1991")
    assert "gender" in reply.prompt
    assert "mobile" in speak("My gender is female").prompt.lower()
    assert "postal code" in speak("My phone number is 7700011122").prompt
    reply = speak("560034")
    assert reply.readback and "5 June 1991" in reply.prompt
    intake.confirmation_played = True

    assert "Which detail" in speak("No").prompt
    assert speak("Date of birth").tool is None
    reply = speak("6 June 1991")
    assert reply.readback and "6 June 1991" in reply.prompt and "Asha Kamath" in reply.prompt
    assert speak("Yes").readback
    intake.confirmation_played = True
    assert speak("Yes, my phone number is 7700011123").readback
    intake.confirmation_played = True
    result = speak("Yes")
    assert result.tool == "register_patient"
    assert result.args == {
        "given": "Asha", "family": "Kamath", "gender": "female", "birth_date": "1991-06-06",
        "phone": "+917700011123", "postal_code": "560034", "language": "en", "caller_confirmed": True,
    }


@pytest.mark.parametrize("skip", ["You can skip that.", "Can I skip it?", "I don't know my PIN code.", "No, I don't have it."])
def test_optional_postal_code_and_spoken_registration_confirmation(skip):
    from agent.voice_booking import VoiceBooking

    intake = VoiceBooking()

    def speak(text):
        return intake.next(text, "CONTACT", phone=None, language="en")

    speak("I need to book an appointment. This is my first visit.")
    assert speak("My name is Vashisht Patel.").prompt.startswith("Thanks, Vashisht.")
    assert "day, month, and year" in speak("I am 19.").prompt
    speak("5 June 2007")
    speak("Male")
    assert "postal code" in speak("7700011122").prompt
    assert "six-digit postal code" in speak("12345").prompt
    recap = speak(skip)
    assert recap.readback and "postal code" not in recap.prompt.lower()
    assert "postal_code" not in intake.draft
    assert speak("Yeah, that's right.").readback

    intake.confirmation_played = True
    unclear = speak("I'm listening.")
    assert not unclear.tool and "Did I get those details right?" in unclear.prompt
    assert intake.step == "registration_confirmation"
    assert not speak("Yes, but wait.").tool
    assert "Which detail" in speak("No, that's not right.").prompt
    assert "birth date" in speak("Can you say that another way?").prompt
    assert speak("Nothing to change.").readback
    assert not speak("Yeah, that's right.").tool
    intake.confirmation_played = True
    success = speak("Yeah, that's right.")
    assert success.tool == "register_patient" and "postal_code" not in success.args



def test_spoken_slot_choice_uses_only_the_options_actually_offered():
    from agent.voice_turn import slot_choice, slot_offer

    slots = [
        {"when": "Monday 14 December, 3:00 PM", "start": "2026-12-14T15:00:00", "doctor": "Dr. Rao"},
        {"when": "Monday 14 December, 4:00 PM", "start": "2026-12-14T16:00:00", "doctor": "Dr. Rao"},
    ]
    assert "3:00 PM or 4:00 PM with Dr. Rao" in slot_offer(slots, "en")
    assert slot_choice("Three works for me.", slots) == 0
    assert slot_choice("I’ll take four in the afternoon.", slots) == 1
    assert slot_choice("Four thirty.", slots) is None
    assert slot_choice("Is four available?", slots) is None
    assert slot_choice("Three works.", [slots[0], slots[0]]) is None



def test_schedule_correction_preserves_the_day_and_rejects_unspecified_exact_time():
    from agent.voice_turn import booking_details, slot_choice, slot_search

    today = datetime(2026, 12, 11).date()
    department, window = booking_details("I want to book an appointment for General Medicine tomorrow morning.", today)
    assert department == "GENM"
    assert window == {"date_from": "2026-12-12", "date_to": "2026-12-12", "part_of_day": "morning"}
    assert slot_search("Actually, afternoon instead.", today, window) == window | {"part_of_day": "afternoon"}
    assert slot_search("Actually, can we do Monday instead, please?", today, window) == {
        "date_from": "2026-12-14", "date_to": "2026-12-14", "part_of_day": "morning",
    }
    assert slot_search("Monday any time", today, window) == {
        "date_from": "2026-12-14", "date_to": "2026-12-14",
    }
    assert slot_search("Actually, Monday at 4 PM.", today, window) is None
    assert slot_choice("Actually, the second one instead.") == 1


@pytest.mark.parametrize(("postal", "skip_otp"), [("560034", False), ("Skip.", False), ("Skip.", True)])
def test_spoken_new_patient_registration_and_corrected_booking(eng, twin_admin, outbox, monkeypatch, postal, skip_otp):
    monkeypatch.setattr(eng, "_skip_demo_registration_otp", skip_otp)
    monkeypatch.setenv("SAHAY_STAFF_KEY", "test-supervisor")
    port = VoiceJourney("http://testserver", eng.twin.base_url)
    port.close()
    with TestClient(create_app(eng), headers={"X-Voice-Key": worker_key()}) as http:
        port.http = http
        agent = Agent(port, phone=None, language="en", live_voice=True, client=object(), trace_dir=None)
        agent.start()
        sid = agent.session_id
        port.register_voice(sid, f"sahay-{uuid4().hex}", {
            "identity": f"caller-{uuid4().hex}", "receipt_hash": receipt_hash(uuid4().hex),
        })

        def speak(text):
            port.current_epoch += 1
            epoch = port.current_epoch
            port.signal(sid, epoch, "start")
            ack = port.signal(sid, epoch, "complete", confirmed=confirms_booking(text))
            events = agent.respond(text, booking_confirmed=ack["confirmed"])
            return list(iter(lambda: port.step(epoch, events), None))

        for line in ("I'd like to book an appointment. This is my first time.", "My name is Asha Kamath",
                     "5 June 1991", "Female", "7700011122"):
            assert any(isinstance(event, Say) for event in speak(line))
        assert any(event.kind == "registration_readback" for event in speak(postal) if isinstance(event, Say))
        assert all(not isinstance(event, ToolUse) for event in speak("yes"))
        assert not outbox

        agent.booking_intake.confirmation_played = True  # the voice worker sets this after completed playout
        events = speak("yes")
        assert [event.name for event in events if isinstance(event, ToolUse)] == ["register_patient"]
        if skip_otp:
            assert not outbox
            assert agent.session["level"] == "MEDIUM"
            assert "get_report_status" not in agent.allowed and "get_bill_status" not in agent.allowed
            assert any("You’re registered." in event.text for event in events if isinstance(event, Say))
            assert not any(event["type"] == "otp_sent" for event in eng.events(agent.journey_id))
        else:
            code = outbox[-1]["code"]
            assert [event.name for event in speak(" ".join(code)) if isinstance(event, ToolUse)] == ["check_otp"]
        assert [event.name for event in speak("General Medicine for a routine check-up")
                if isinstance(event, ToolUse)] == ["start_booking"]

        start = datetime.fromisoformat(eng.twin.slots(department_id="GENM")[0]["start"])
        monkeypatch.setattr(port.clock, "now", lambda: start - timedelta(days=1))
        assert [event.name for event in speak("tomorrow") if isinstance(event, ToolUse)] == ["get_slots"]
        first = next(event for event in speak("option one") if isinstance(event, ToolUse))
        port.signal(sid, port.current_epoch, "readback", hold_id=first.data["hold_id"])

        assert [event.name for event in speak("no") if isinstance(event, ToolUse)] == ["release_hold"]
        assert eng.voice.get(session_id=sid)["write_status"] is None
        assert [event.name for event in speak("tomorrow") if isinstance(event, ToolUse)] == ["get_slots"]
        hold = next(event for event in speak("option one") if isinstance(event, ToolUse))
        assert hold.ok and hold.data["hold_id"] != first.data["hold_id"]
        port.signal(sid, port.current_epoch, "readback", hold_id=hold.data["hold_id"])
        booked = next(event for event in speak("yes") if isinstance(event, ToolUse))
        assert booked.ok and booked.name == "book_appointment"
        assert twin_admin.get(f"/appointments/{booked.data['appointment_id']}").json()["status"] == "booked"
        assert eng.verify_chain(agent.journey_id).ok


def test_returning_caller_can_restart_abandoned_search_after_reverification(eng, twin_admin, monkeypatch):
    sid = verified_session(eng, twin_admin, RAMESH)
    first = held_slot(eng, sid)
    assert first["ok"]
    eng.call(sid, "end_call")
    new = eng.open_session(None, "voice")["session_id"]

    def no_lookup(*args, **kwargs):
        raise AssertionError("Voice identity verification does not need an appointment list")

    monkeypatch.setattr(eng.twin, "appointments", no_lookup)
    verified = eng.call(new, "verify_identity", {
        "name": RAMESH["name"], "birth_date": dob(twin_admin, RAMESH["ref"]), "include_upcoming": False,
    })
    assert verified["ok"] and verified["journey"]["state"] == "SLOT_HELD"
    args = {"department_id": "GENM", "reason": "routine visit"}
    assert eng.call(new, "start_booking", args)["error"]["code"] == "booking_in_progress"
    assert eng.call(new, "start_booking", args | {"restart": True})["journey"]["state"] == "INTAKE"
    assert eng.call(new, "get_slots", {})["ok"]


def test_restart_cannot_erase_an_uncertain_booking(voice, eng):
    sid, hold_id, _, _, _, signal, _ = voice
    confirmed(signal, hold_id)
    eng.voice.dispatch_booking(sid, 2, hold_id)
    eng.voice.booking_result(sid, hold_id, "unknown")
    signal(3, "start")
    signal(3, "complete")
    result = eng.call(sid, "start_booking", {"department_id": "GENM", "reason": "new visit", "restart": True},
                      voice_epoch=3)
    assert result["error"]["code"] == "booking_pending"
    assert eng.voice.get(session_id=sid)["write_status"] == "unknown"
