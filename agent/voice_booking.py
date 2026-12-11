"""Structured booking intake for clear spoken answers.

Free-form requests still reach the receptionist. Every state-changing action
goes through the existing Journey Engine tools and verification checks.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
import re
from typing import Any
from unicodedata import category, decimal

from journey.redact import normalise_phone
from safety.lexicon import confirms_booking, is_clear_yes, normalise
from safety.scripts import pick


_NEW = re.compile(r"\b(?:first time|first visit|never (?:been|visited)|new patient|not been before|"
                  r"(?:haven't|have not) (?:been|visited)|pehli baar)\b|पहली बार|ಮೊದಲ ಬಾರಿ")
_RETURNING = re.compile(r"(?:yes|yes i have|i(?:'ve| have) (?:been|visited)(?: here| there)? before|"
                        r"i(?:'m| am) an existing patient|returning patient|haan pehle aaya hoon|"
                        r"हाँ पहले आ चुका हूँ|ಹೌದು ಮೊದಲು ಬಂದಿದ್ದೇನೆ)")
_BOOKING_WORD = r"(?:appointment|अपॉइंटमेंट|अपॉइन्टमेंट|अपॉइंटमेन्ट|ಅಪಾಯಿಂಟ್ಮೆಂಟ್|ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್)"
_SIMPLE_BOOKING = re.compile(
    r"(?:(?:hi|hey|hello|can you hear me|are you there|then|yes|okay|ok|um|uh)\s+)*"
    r"(?:(?:(?:i (?:would like|want|wanted|need|just want|just wanted|just need) to|i'd like to|"
    r"can i|could i|can you|could you|can you help me|could you help me|please) )?"
    r"(?:book|schedule|make|get|set up|arrange) (?:me )?(?:an? |one |my )?(?:doctor's )?appointment"
    r"|(?:i (?:would like|want|wanted|need)|i'd like) (?:an? |one )?appointment"
    r"|(?:an? )?(?:new )?appointment|book|(?:i(?:\'d like| want| wanted| need) to |can i )see (?:a |the )doctor"
    rf"|(?:mujhe |मुझे |nange |nanage |ನನಗೆ )?(?:ek |एक )?{_BOOKING_WORD}"
    r"(?: (?:book karna hai|book karni hai|chahiye|karwana hai|(?:बुक|book) करनी है|(?:बुक|book) करना है|चाहिए|"
    r"beku|maadi|book maadi|ಬೇಕು|ಮಾಡಿ|ಬುಕ್ ಮಾಡಿ))"
    r")(?: please)?"
)
_APPOINTMENT = re.compile(r"\b(?:book|make|schedule|get|arrange) (?:me )?(?:an? |my |new )?(?:doctor's )?appointment\b|"
                          r"\b(?:need|want|wanted|would like) (?:an?|new|one) appointment\b|"
                          r"\bbook (?:a |an )?(?:visit|consultation)\b")
_OTHER_APPOINTMENT_INTENT = re.compile(
    r"\b(?:cancel|move|reschedule|change|already|don't|do not|didn't|did not|no longer|for my|for someone)\b|"
    r"रद्द|बदल|ಕ್ಯಾನ್ಸಲ್|ರದ್ದು|ಬದಲಾಯಿಸ"
)
_PATIENT_STATUS = {
    "en": "Have you been to our hospital before?",
    "hi-en": "ज़रूर। क्या आप पहले भी हमारे hospital आए हैं?",
    "hi": "ज़रूर। क्या आप पहले भी हमारे अस्पताल आए हैं?",
    "kn": "ಖಂಡಿತ. ನೀವು ಮೊದಲು ನಮ್ಮ ಆಸ್ಪತ್ರೆಗೆ ಬಂದಿದ್ದೀರಾ?",
}
_ASK_NAME = {
    "en": "Can I take your full name?",
    "hi-en": "आपका पूरा नाम क्या है?",
    "hi": "आपका पूरा नाम क्या है?",
    "kn": "ನಿಮ್ಮ ಪೂರ್ಣ ಹೆಸರು ಹೇಳುತ್ತೀರಾ?",
}
_ASK_DOB = {
    "en": "And what’s your date of birth?",
    "hi-en": "और आपकी date of birth क्या है?",
    "hi": "और आपकी जन्मतिथि क्या है?",
    "kn": "ನಿಮ್ಮ ಹುಟ್ಟಿದ ದಿನಾಂಕ ಏನು?",
}
_DOB_AFTER_NAME = {
    "en": "Thanks, {name}. What’s your date of birth?",
    "hi-en": "शुक्रिया, {name}। आपकी date of birth क्या है?",
    "hi": "शुक्रिया, {name}। आपकी जन्मतिथि क्या है?",
    "kn": "ಧನ್ಯವಾದಗಳು, {name}. ನಿಮ್ಮ ಹುಟ್ಟಿದ ದಿನಾಂಕ ಏನು?",
}
_DOB_DETAIL = {
    "en": "For the hospital record, could you give me the day, month, and year you were born?",
    "hi-en": "Hospital के record के लिए जन्म का दिन, महीना और साल बता दीजिए।",
    "hi": "अस्पताल के रिकॉर्ड के लिए जन्म का दिन, महीना और साल बता दीजिए।",
    "kn": "ಆಸ್ಪತ್ರೆಯ ದಾಖಲೆಗಾಗಿ ಹುಟ್ಟಿದ ದಿನ, ತಿಂಗಳು ಮತ್ತು ವರ್ಷ ಹೇಳುತ್ತೀರಾ?",
}
_ASK_GENDER = {
    "en": "For your record, how would you like me to list your gender?",
    "hi-en": "आपके record में gender क्या लिखूँ?",
    "hi": "आपके अस्पताल के रिकॉर्ड में लिंग क्या लिखूँ?",
    "kn": "ನಿಮ್ಮ ದಾಖಲೆಯಲ್ಲಿ ಲಿಂಗ ಏನೆಂದು ನಮೂದಿಸಲಿ?",
}
_GENDER_REPAIR = {
    "en": "I missed that. Should I put male, female, or other?",
    "hi-en": "सुन नहीं पाया। Male, female, या other में से क्या लिखूँ?",
    "hi": "सुन नहीं पाया। पुरुष, महिला, या अन्य में से क्या लिखूँ?",
    "kn": "ಅದು ಸರಿಯಾಗಿ ಕೇಳಿಸಲಿಲ್ಲ. ಪುರುಷ, ಮಹಿಳೆ ಅಥವಾ ಇತರೆ ಎಂದು ನಮೂದಿಸಲೇ?",
}
_GENDER_OPTIONS = {
    "en": "You can say male, female, or other. If you’d rather finish with reception, say staff.",
    "hi-en": "Male, female या other बता सकते हैं। Reception से बात करनी है तो staff बोलिए।",
    "hi": "पुरुष, महिला या अन्य बता सकते हैं। रिसेप्शन से बात करनी है तो staff बोलिए।",
    "kn": "ಪುರುಷ, ಮಹಿಳೆ ಅಥವಾ ಇತರೆ ಎಂದು ಹೇಳಬಹುದು. ಸಿಬ್ಬಂದಿಯೊಂದಿಗೆ ಮಾತಾಡಲು staff ಎಂದು ಹೇಳಿ.",
}
_ASK_PHONE = {
    "en": "Got it. What mobile number should I use?",
    "hi-en": "ठीक है। कौन-सा mobile number लिखूँ?",
    "hi": "ठीक है। कौन-सा मोबाइल नंबर लिखूँ?",
    "kn": "ಸರಿ. ಯಾವ ಮೊಬೈಲ್ ಸಂಖ್ಯೆಯನ್ನು ನಮೂದಿಸಲಿ?",
}
_ASK_PIN = {
    "en": "What’s your area’s postal code? You can say skip.",
    "hi-en": "आपके इलाके का PIN code क्या है? चाहें तो skip बोल दीजिए।",
    "hi": "आपके इलाके का पिन कोड क्या है? चाहें तो इसे छोड़ सकते हैं।",
    "kn": "ನಿಮ್ಮ ಪ್ರದೇಶದ ಪಿನ್ ಕೋಡ್ ಏನು? ಬೇಕಾದರೆ ಬಿಡಿ ಎಂದು ಹೇಳಿ.",
}
_PIN_REPAIR = {
    "en": "Could you give me the six-digit postal code, or just say skip?",
    "hi-en": "छह अंकों का PIN code बताएँगे? चाहें तो skip बोल दीजिए।",
    "hi": "छह अंकों का पिन कोड बताइए, या इसे छोड़ दीजिए।",
    "kn": "ಆರು ಅಂಕಿಯ ಪಿನ್ ಕೋಡ್ ಹೇಳಿ, ಅಥವಾ ಬಿಡಿ ಎಂದು ಹೇಳಿ.",
}
_REGISTRATION_CONFIRM = {
    "en": "Did I get those details right? A yes or no is fine.",
    "hi-en": "Details ठीक हैं? बस हाँ या नहीं बता दीजिए।",
    "hi": "क्या ये जानकारी सही है? बस हाँ या नहीं बता दीजिए।",
    "kn": "ವಿವರಗಳು ಸರಿಯಾಗಿವೆಯೇ? ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಹೇಳಿ.",
}
_ASK_CORRECTION = {
    "en": "Of course. Which detail should I change?",
    "hi-en": "जी। कौन-सी detail बदलूँ?",
    "hi": "जी। कौन-सी जानकारी बदलूँ?",
    "kn": "ಸರಿ. ಯಾವ ವಿವರವನ್ನು ಬದಲಿಸಲಿ?",
}
_CORRECTION_DETAIL = {
    "en": "Which detail is off? You can say name, birth date, mobile number, or another detail.",
    "hi-en": "कौन-सी detail गलत है? नाम, date of birth, mobile number या कोई और जानकारी बता दीजिए।",
    "hi": "कौन-सी जानकारी गलत है? नाम, जन्मतिथि, मोबाइल नंबर या कोई और जानकारी बता दीजिए।",
    "kn": "ಯಾವ ವಿವರ ತಪ್ಪಾಗಿದೆ? ಹೆಸರು, ಹುಟ್ಟಿದ ದಿನಾಂಕ, ಮೊಬೈಲ್ ಸಂಖ್ಯೆ ಅಥವಾ ಬೇರೆ ವಿವರ ಹೇಳಿ.",
}
_FIELDS = {
    "name": r"(?:full name|name|पूरा नाम|नाम|ಪೂರ್ಣ ಹೆಸರು|ಹೆಸರು)",
    "birth_date": r"(?:date of birth|birth date|birthday|dob|जन्मतिथि|ಜನ್ಮ ದಿನಾಂಕ|ಹುಟ್ಟಿದ ದಿನಾಂಕ)",
    "gender": r"(?:gender|लिंग|ಲಿಂಗ)",
    "phone": r"(?:mobile number|phone number|mobile|phone|मोबाइल नंबर|ಮೊಬೈಲ್ ಸಂಖ್ಯೆ)",
    "postal_code": r"(?:postal code|pin code|pin|पिन कोड|ಪಿನ್ ಕೋಡ್)",
}
_FIELD = re.compile(
    r"(?:(?:actually|sorry|yes|no|correct|change|please)\b[ ,.:]+)*(?:(?:my|the) )?"
    r"(?P<field>" + "|".join(f"(?P<{key}>{pattern})" for key, pattern in _FIELDS.items())
    + r")(?!\w)(?: (?:is|should be|to|है))?[ ,.:]*?(?P<value>.*)", re.IGNORECASE,
)
_GENDERS = {
    "female": "female", "woman": "female", "femail": "female", "फीमेल": "female", "फ़ीमेल": "female",
    "महिला": "female", "स्त्री": "female", "mahila": "female", "ಮಹಿಳೆ": "female", "ಫೀಮೇಲ್": "female",
    "male": "male", "man": "male", "mail": "male", "मेल": "male", "पुरुष": "male", "पुरूष": "male",
    "purush": "male", "ಪುರುಷ": "male", "ಮೇಲ್": "male",
    "other": "other", "अन्य": "other", "ಇತರೆ": "other",
}
_GENDER_FILLER = re.compile(
    r"(?<!\S)(?:i am|i'm|my gender is|gender is|mark me as|put me down as|"
    r"you can put|मैं|ನಾನು|yes|yeah|uh|um|please|a|an|as|हूँ|हूं|है|जी|haan|hai)(?!\S)"
)
_SKIP_PIN = re.compile(
    r"(?:(?:you can|can you|can we|can i|could you|could we|could i|let'?s|please|just|i'?ll|i(?: would|'d) like to|i want to) )?"
    r"(?:skip|leave out|leave blank|leave) (?:the )?(?:it|that|this|this one|that one|pin|pin code|postal code)"
    r"(?: for now)?(?: please)?"
)
_PIN_UNAVAILABLE = re.compile(
    r"(?:i (?:don't|do not) (?:know|remember|have|want to share|want to give)|i'd rather not (?:give|share)) "
    r"(?:(?:my|the|that|a) )?(?:it|postal code|pin(?: code)?)(?: right now| handy)?"
)
_PIN_DECLINES = {
    "skip", "skip please", "no", "no thanks", "i don't know", "i do not know", "i don't remember",
    "i don't have it handy", "i don't have it", "i'd rather not", "i'd rather not share it",
    "i don't want to give it", "i don't want to share it", "leave it blank",
    "skip kar do", "chhod dijiye", "nahi pata", "नहीं पता", "याद नहीं", "छोड़ दीजिए", "स्किप कर दो",
    "ಬಿಡಿ", "ಗೊತ್ತಿಲ್ಲ", "ಬೇಡ",
}
_NO = {"no", "no that's wrong", "no it is wrong", "that's wrong", "nahi", "नहीं", "illa", "ಇಲ್ಲ"}
_REGISTRATION_YES = {
    "yeah", "yep", "yes that's right", "yeah that's right", "yes that's correct", "yes that's accurate",
    "that's right", "that's all correct", "yes that's all correct", "yes all correct", "yes everything is correct",
    "haan theek hai", "हाँ ठीक है", "हाँ सब सही है", "सब सही है", "ಎಲ್ಲವೂ ಸರಿ",
}
_REGISTRATION_REJECT = _NO | {"no that is not right", "no that's not right", "not quite", "that's not right", "that's incorrect",
                             "no i need to change something", "one detail is wrong", "कुछ गलत है"}
_KEEP_DETAILS = {"nothing", "no changes", "nothing to change", "don't change anything", "keep it as it is",
                 "कुछ नहीं", "कुछ मत बदलो", "ಏನೂ ಬೇಡ"}
_EXPLICIT_EDIT = re.compile(r"^(?:(?:actually|sorry|please) )*(?:no|change|correct) ")
_AGE_ANSWER = re.compile(r"(?:(?:i am|i'm|my age is|age) )?\d{1,3}(?: years? old)?")

_NAME_PREFIX = re.compile(
    r"^(?:(?:my (?:full )?name is|my name's|i am|i'm|this is|मेरा (?:पूरा )?नाम|ನನ್ನ ಹೆಸರು) )", re.IGNORECASE,
)
_DOB_PREFIX = re.compile(
    r"^(?:(?:my )?(?:date of birth|birthday|dob)(?: is)?|i was born(?: on)?|"
    r"(?:मेरी )?(?:जन्मतिथि|जन्म तारीख)|मेरा जन्म|(?:ನನ್ನ )?(?:ಹುಟ್ಟಿದ ದಿನಾಂಕ|ಜನ್ಮ ದಿನಾಂಕ))[ :,]*",
    re.IGNORECASE,
)
_HINDI_MONTHS = dict(zip(
    ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"),
    ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"),
))
_HINDI_MONTHS.update({"फरवरी": "February", "सितम्बर": "September", "नवम्बर": "November", "दिसम्बर": "December"})
_OTP = re.compile(r"(?:(?:my |the )?(?:code|otp)(?: is)?[ :,-]*)?((?:[0-9][ ,.-]*){6})[.!]?", re.IGNORECASE)
_DIGITS = dict(zip(("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"), "0123456789"))
_ADMIN = re.compile(r"\b(?:appointment|doctor|please|help|can|could|actually|sorry|cancel|reschedule|"
                    r"yes|no|book|change|other|instead|mother|father|sister|brother|daughter|son)\b", re.IGNORECASE)


@dataclass(frozen=True)
class BookingAction:
    prompt: str = ""
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    readback: bool = False


def registration_gender(text: str) -> str | None:
    """Interpret short answers only when the registration is asking for this field."""
    words = _GENDER_FILLER.sub(" ", normalise(text)).split()
    values = {_GENDERS.get(word) for word in words}
    return values.pop() if len(values) == 1 else None


def _birth_date(text: str) -> str | None:
    value = _DOB_PREFIX.sub("", text.strip()).rstrip(".।").strip().removeprefix("है ").removesuffix(" है")
    value = " ".join(_HINDI_MONTHS.get(word, word) for word in _ascii_digits(value).split())
    value = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", value, flags=re.IGNORECASE)
    value = re.sub(r",|\bof\b", " ", value)
    value = " ".join(value.split())
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y"):
        try:
            result = datetime.strptime(value, fmt).date()
            return result.isoformat() if date(1900, 1, 1) <= result <= date.today() else None
        except ValueError:
            continue
    return None


def _name(text: str) -> str | None:
    value = _NAME_PREFIX.sub("", text.strip()).rstrip(".।").strip().removesuffix(" है")
    parts = value.split()
    if not 2 <= len(parts) <= 5 or _ADMIN.search(value):
        return None
    if all(part[0].isalpha() and all(c.isalpha() or category(c).startswith("M") or c in "-'’" for c in part)
           for part in parts):
        return " ".join(parts)
    return None


def _ascii_digits(text: str) -> str:
    return "".join(str(decimal(char)) if char.isdecimal() else char for char in text)


def _spoken_digits(text: str) -> str:
    return re.sub(r"\b(?:" + "|".join(_DIGITS) + r")\b",
                  lambda match: _DIGITS[match[0].lower()], _ascii_digits(text), flags=re.IGNORECASE)


def otp_code(text: str) -> str | None:
    if match := _OTP.fullmatch(_spoken_digits(text.strip())):
        return re.sub(r"[^0-9]", "", match[1])
    return None


def requests_booking(text: str) -> bool:
    words = normalise(text)
    return not _OTHER_APPOINTMENT_INTENT.search(words) and bool(
        _SIMPLE_BOOKING.fullmatch(words) or _APPOINTMENT.search(words)
    )


def booking_opening(text: str, language: str) -> str | None:
    if _SIMPLE_BOOKING.fullmatch(normalise(text)):
        return pick(_PATIENT_STATUS, language)
    return None


def _phone(text: str, caller_id: str | None) -> str | None:
    value = caller_id if normalise(text) in {"use this number", "this number", "same number", "यही नंबर"} else _spoken_digits(text)
    if value and re.fullmatch(r"[+() ,.0-9-]+", value.strip()):
        return normalise_phone(value)
    return None


def confirms_registration(text: str) -> bool:
    return confirms_booking(text) or ("?" not in text and normalise(text) in _REGISTRATION_YES)


def _pin(text: str) -> str | None:
    words = normalise(text).removeprefix("no ")
    if words in _PIN_DECLINES or _SKIP_PIN.fullmatch(words) or _PIN_UNAVAILABLE.fullmatch(words):
        return ""
    digits = re.sub(r"[ ,.-]", "", _spoken_digits(text.strip().rstrip("।")))
    return digits if re.fullmatch(r"[0-9]{6}", digits) else None


class VoiceBooking:
    def __init__(self):
        self.step: str | None = None
        self.name: str | None = None
        self.draft: dict[str, str] = {}
        self.confirmation_played = False
        self.correction_field: str | None = None
        self.gender_retries = 0

    def reset(self):
        self.step = self.name = self.correction_field = None
        self.draft.clear()
        self.confirmation_played = False
        self.gender_retries = 0

    def next_question(self, language: str) -> str | None:
        if self.step in {"registration_name", "verification_name"}:
            return pick(_ASK_NAME, language)
        if self.step in {"registration_dob", "verification_dob"}:
            return pick(_ASK_DOB, language)
        prompt = {
            "patient_status": _PATIENT_STATUS, "gender": _ASK_GENDER, "phone": _ASK_PHONE, "pin": _ASK_PIN,
            "registration_correction": _ASK_CORRECTION,
        }.get(self.step)
        return pick(prompt, language) if prompt else None

    def registration_readback(self, language: str) -> BookingAction:
        self.step = "registration_confirmation"
        self.correction_field = None
        self.confirmation_played = False
        d = self.draft
        d["language"] = "hi" if language == "hi-en" else language
        dob = datetime.fromisoformat(d["birth_date"]).strftime("%d %B %Y")
        name = f"{d['given']} {d['family']}"
        mobile = ", ".join(d["phone"][-10:])
        pin = ", ".join(d.get("postal_code", ""))
        gender = pick({
            "en": {"male": "male", "female": "female", "other": "other"},
            "hi": {"male": "पुरुष", "female": "महिला", "other": "अन्य"},
            "kn": {"male": "ಪುರುಷ", "female": "ಮಹಿಳೆ", "other": "ಇತರೆ"},
        }, language)[d["gender"]]
        pin_label = pick({"en": "PIN code", "hi-en": "PIN code", "hi": "पिन कोड", "kn": "ಪಿನ್ ಕೋಡ್"}, language)
        pin_line = f" {pin_label}, {pin}." if pin else ""
        line = pick({
            "en": f"Let me check I got that right. {name}, born {dob}. Gender, {gender}. Mobile, {mobile}.{pin_line} Is that right?",
            "hi-en": f"एक बार check कर लें। {name}, जन्म {dob}। Gender, {gender}। Mobile, {mobile}.{pin_line} सब ठीक है?",
            "hi": f"एक बार देख लें। {name}, जन्म {dob}। लिंग, {gender}। मोबाइल, {mobile}.{pin_line} सब ठीक है?",
            "kn": f"ವಿವರಗಳು ಸರಿಯಾಗಿವೆಯೇ ನೋಡೋಣ. {name}, ಜನ್ಮ ದಿನಾಂಕ {dob}. ಲಿಂಗ, {gender}. ಮೊಬೈಲ್, {mobile}.{pin_line} ಸರಿಯೇ?",
        }, language)
        return BookingAction(line, readback=True)

    def _correct(self, text: str, phone: str | None, language: str) -> BookingAction | None:
        prompts = {"name": _ASK_NAME, "birth_date": _ASK_DOB, "gender": _ASK_GENDER,
                   "phone": _ASK_PHONE, "postal_code": _ASK_PIN}
        field, value = self.correction_field, text
        if match := _FIELD.fullmatch(text.strip().rstrip(".!?")):
            field = next(key for key in _FIELDS if match[key])
            value = match["value"].strip()
        if not field:
            return None
        if self.step == "registration_confirmation" and not value and not _EXPLICIT_EDIT.match(normalise(text)):
            return None
        corrected = {"name": _name, "birth_date": _birth_date, "gender": registration_gender,
                     "phone": lambda t: _phone(t, phone), "postal_code": _pin}[field](value)
        if corrected is None:
            if self.step in {"registration_confirmation", "registration_correction"}:
                self.step = "registration_correction"
                self.correction_field = field
                return BookingAction(pick(prompts[field], language))
            return None
        if field == "name":
            self.name = corrected
            self.draft["given"], self.draft["family"] = corrected.split(maxsplit=1)
        elif corrected:
            self.draft[field] = corrected
        else:
            self.draft.pop(field, None)
        if self.step in {"registration_confirmation", "registration_correction"} or (
            self.step == "pin" and field == "postal_code"
        ):
            return self.registration_readback(language)
        if self.step == "gender" and field == "gender":
            self.step = "pin" if "phone" in self.draft else "phone"
        if self.step == "phone" and field == "phone":
            self.step = "pin"
        if self.step == "pin" and "postal_code" in self.draft:
            return self.registration_readback(language)
        return BookingAction(self.next_question(language))

    def next(self, text: str, state: str, *, phone: str | None, language: str) -> BookingAction | None:
        code = otp_code(text)
        if state == "REGISTERING" and code:
            return BookingAction(tool="check_otp", args={"code": code})
        if state not in {"CONTACT", "INFO_ONLY", "IDENTIFYING"}:
            return None
        words = normalise(text)
        if self.step in (None, "patient_status") and requests_booking(text):
            self.reset()
            self.step = "registration_name" if _NEW.search(words) else "patient_status"
            return BookingAction(self.next_question(language))
        if self.step == "patient_status":
            if _NEW.search(words) or words in _NO | {"no i haven't", "no i have not", "nahin"}:
                self.step = "registration_name"
                return BookingAction(pick(_ASK_NAME, language))
            if _RETURNING.fullmatch(words) or is_clear_yes(text):
                self.step = "verification_name"
                return BookingAction(pick(_ASK_NAME, language))
        if self.step in {"registration_name", "verification_name"}:
            pieces = re.split(r",\s*|\s+(?:and\s+)?(?=(?:my )?(?:date of birth|birthday|dob)|i was born)",
                              text.strip(), maxsplit=1, flags=re.IGNORECASE)
            if value := _name(pieces[0]):
                self.name = value
                self.step = self.step.replace("_name", "_dob")
                if len(pieces) == 2 and _birth_date(pieces[1]):
                    return self.next(pieces[1], state, phone=phone, language=language)
                return BookingAction(pick(_DOB_AFTER_NAME, language).format(name=value.split()[0]))
        if self.step in {"registration_dob", "verification_dob"} and _AGE_ANSWER.fullmatch(words):
            return BookingAction(pick(_DOB_DETAIL, language))
        if self.step in {"registration_dob", "verification_dob"} and (dob := _birth_date(text)):
            if self.step == "verification_dob":
                self.step = None
                return BookingAction(tool="verify_identity", args={"name": self.name, "birth_date": dob, "include_upcoming": False})
            given, family = self.name.split(maxsplit=1)
            self.draft.update(given=given, family=family, birth_date=dob)
            self.step = "gender" if "gender" not in self.draft else "phone"
            return BookingAction(self.next_question(language))
        if self.step == "registration_confirmation":
            if confirms_registration(text):
                if not self.confirmation_played:
                    return self.registration_readback(language)
                self.confirmation_played = False
                self.step = None
                return BookingAction(tool="register_patient", args=self.draft | {"caller_confirmed": True})
            if words == "start over":
                self.reset()
                self.step = "registration_name"
                return BookingAction(pick(_ASK_NAME, language))
            if words in _REGISTRATION_REJECT:
                self.confirmation_played = False
                self.step = "registration_correction"
                return BookingAction(pick(_ASK_CORRECTION, language))
        if self.step == "registration_correction" and (words in _KEEP_DETAILS or confirms_registration(text)):
            return self.registration_readback(language)
        if self.step in {"gender", "phone", "pin", "registration_confirmation", "registration_correction"}:
            if correction := self._correct(text, phone, language):
                return correction
        if self.step == "registration_correction":
            return BookingAction(pick(_CORRECTION_DETAIL, language))
        if self.step == "gender":
            value = registration_gender(text)
            if value is None:
                self.gender_retries += 1
                return BookingAction(pick(_GENDER_REPAIR if self.gender_retries == 1 else _GENDER_OPTIONS, language))
            self.draft["gender"] = value
            self.step = "pin" if "phone" in self.draft else "phone"
            if self.step == "pin" and "postal_code" in self.draft:
                return self.registration_readback(language)
            return BookingAction(self.next_question(language))
        if self.step == "phone" and (value := _phone(text, phone)):
            self.draft["phone"] = value
            if "postal_code" in self.draft:
                return self.registration_readback(language)
            self.step = "pin"
            return BookingAction(pick(_ASK_PIN, language))
        if self.step == "pin":
            value = _pin(text)
            if value is None:
                return BookingAction(pick(_PIN_REPAIR, language))
            if value:
                self.draft["postal_code"] = value
            else:
                self.draft.pop("postal_code", None)
            return self.registration_readback(language)
        if self.step == "registration_confirmation":
            if not self.confirmation_played:
                return self.registration_readback(language)
            return BookingAction(pick(_REGISTRATION_CONFIRM, language))
        return None
