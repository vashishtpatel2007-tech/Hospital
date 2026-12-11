"""Credential-free rehearsal of the three required journeys."""
import re
from datetime import timedelta

from agent.brain import Agent
from agent.port import LocalJourney
from safety import lexicon
from knowledge.catalog import lookup, PREP
from journey.twin_client import TwinUnavailable

PHONE = {"new": "+917700011122", "returning": "+919845012345", "urgent": None}


class Rehearsal:
    def __init__(self, engine, scenario: str, demo_codes: dict[str, str]):
        self.engine = engine
        self.demo_codes = demo_codes
        self.scenario = scenario
        self.agent = Agent(LocalJourney(engine), phone=PHONE[scenario], channel="web", language="en", trace_dir=None)
        self.prompt = "I'd like to book my first visit." if scenario == "new" else (
            "I need to reschedule my appointment." if scenario == "returning" else "Seene mein bahut dard ho raha hai.")
        self.step = 0
        self.slot = None

    def start(self):
        return self.result(self.agent.start()[0].text)

    def result(self, text):
        return {"session": self.agent.session_id, "text": text, "suggestion": self.prompt,
                "state": self.agent.journey.get("state"), "urgency": self.agent.journey.get("urgency")}

    def tool(self, tool_name, **args):
        use, result = self.agent._engine_raw(tool_name, args, "ai")
        if not use.ok:
            raise ValueError(result["error"]["message"])
        return use.data

    def turn(self, text):
        if lexicon.top_flag(text) or lexicon.wants_human(text):
            self.prompt = ""
            return self.result(self.agent.turn(text).text)
        if lookup(text) or PREP.search(text):
            if self.step == 6:
                self.prompt = ""
            reply = self.result(self.agent.turn(text).text)
            if policy := lookup(text):
                if not PREP.search(text):
                    reply["source"] = policy.id + " · " + policy.title
            return reply
        try:
            return self.result(self.advance(text))
        except TwinUnavailable:
            self.tool("create_callback", reason="Hospital system unavailable during rehearsal")
            return self.result("The hospital system is unavailable. I have queued a request for staff.")
        except ValueError as error:
            return self.result(str(error))

    def advance(self, text):
        if self.step == 0 and self.scenario == "urgent":
            return "Tell me why you are calling or say staff."
        if self.step == 0 and self.scenario == "new":
            self.prompt = "Yes, please."
            self.step = 1
            return "For this rehearsal, your registration uses the synthetic patient Asha Kamath. May I register you?"
        if self.step == 0:
            self.prompt = "My date of birth is " + self.engine.twin.patient("P-1001")["birthDate"] + "."
            self.step = 3
            return "I can help move your appointment. Please tell me the date of birth for the demo patient Ramesh Sharma."
        if self.step == 1:
            if not lexicon.is_clear_yes(text):
                return "Please confirm that I can register the demo patient."
            result = self.tool("register_patient", given="Asha", family="Kamath", gender="female",
                               birth_date="1991-06-05", phone=PHONE["new"], postal_code="560034",
                               language="en", caller_confirmed=True)
            if result.get("status") != "otp_sent":
                return "This synthetic registration needs staff review. Start a fresh demo to rehearse registration."
            self.prompt = "My code is " + self.demo_codes[PHONE["new"]] + "."
            self.step = 2
            return "Please read the one-time code shown in the simulated message below."
        if self.step == 2:
            match = re.search(r"\b[0-9]{6}\b", text)
            if not match:
                return "Please enter the six-digit code from the simulated message."
            self.tool("check_otp", code=match.group())
            self.tool("start_booking", reason="first visit", department_id="GENM")
        if self.step == 3:
            match = re.search(r"\b\d{4}-\d\d-\d\d\b", text)
            if not match:
                return "Please enter the demo date as year, month and day."
            self.tool("verify_identity", name="Ramesh Sharma", birth_date=match.group())
            appts = self.tool("list_appointments")["appointments"]
            if not appts:
                return "There is no appointment to move. I can ask staff for help."
            self.tool("start_reschedule", appointment_id=appts[0]["appointment_id"])
        if self.step in (2, 3):
            visit_from = self.agent.port.now().date() + timedelta(days=2)
            slots = self.tool("get_slots", part_of_day="morning", date_from=visit_from.isoformat())["slots"]
            if not slots:
                self.prompt = ""
                return "There are no morning slots available. Say staff and I can request their help."
            self.slot = slots[0]
            self.prompt = "The first slot works."
            self.step = 4
            return f"I found {self.slot['when']} with {self.slot['doctor']}. Does that time work?"
        if self.step == 4:
            if not lexicon.is_clear_yes(text) and "works" not in text.lower():
                return "Please confirm if the offered time works."
            held = self.tool("hold_slot", slot_id=self.slot["slot_id"])
            self.prompt = "Yes, please."
            self.step = 5
            return f"I've held {held['read_back']}. Shall I confirm it?"
        if self.step == 5:
            if not lexicon.is_clear_yes(text):
                return "Please say yes to confirm the appointment."
            booked = self.tool("book_appointment", patient_confirmed=True)
            self.prompt = "What should I bring?"
            self.step = 6
            return f"Confirmed. Your appointment reference is {booked['appointment_id']}."
        self.prompt = ""
        return "Say what should I bring to hear the approved visit checklist, or say staff."
