"""Small, exact interpretations for common spoken front-desk replies."""

from datetime import date, datetime, timedelta
import re

from agent.voice_booking import booking_opening, requests_booking
from safety.lexicon import normalise
from safety.scripts import pick


_DEPARTMENTS = {
    "cardiology": "CARD", "general medicine": "GENM",
    "orthopaedics": "ORTH", "orthopedics": "ORTH", "ent": "ENT",
    "dermatology": "DERM", "neurology": "NEUR", "paediatrics": "PAED",
    "pediatrics": "PAED", "ophthalmology": "OPHT", "radiology": "RADI",
}
_DEPT = "|".join(_DEPARTMENTS)
_DIRECTIONS = re.compile(
    rf"(?:where is (?:the )?(?P<where>{_DEPT})(?: department)?"
    rf"|(?:which|what) floor is (?:the )?(?P<floor>{_DEPT})(?: on)?"
    rf"|(?P<mixed>{_DEPT}) (?:kis floor par hai|kahaan hai|kahan hai))"
)
_DOCTOR_SEARCH = re.compile(
    rf"(?:can you (?:find|show me)|please (?:find|show me)|is there) a "
    rf"(?P<gender>woman|female|man|male) doctor in (?:the )?(?P<department>{_DEPT})(?: department)?"
)
_SPECIALISTS = {
    "cardiologist": "CARD", "dermatologist": "DERM", "neurologist": "NEUR",
    "pediatrician": "PAED", "paediatrician": "PAED", "ophthalmologist": "OPHT",
}
_SPECIALIST = re.compile(
    r"(?:could you (?:help me )?find|can you (?:help me )?find|please find|is there) a "
    rf"(?P<gender>woman|female|man|male) (?P<role>{'|'.join(_SPECIALISTS)})"
)

_MIC_CHECK = re.compile(r"(?:(?:hi there|hello there|hi|hello|can you hear me|are you there|नमस्ते|ನಮಸ್ಕಾರ)(?: |$))+")
_INTERPRETER = re.compile(r"(?:please |can you |could you )?(?:arrange|find|call|get) (?:me )?(?:a |an )?(?:translator|interpreter)")
_APPOINTMENT_CHANGE = re.compile(r"\b(?:reschedule|cancel|change|move)\b.{0,24}\b(?:appointment|booking)\b")


_LANGUAGE_NAMES = {
    "english": "en", "अंग्रेजी": "en", "अंग्रेज़ी": "en", "इंग्लिश": "en", "ಇಂಗ್ಲಿಷ್": "en",
    "hindi": "hi", "हिंदी": "hi", "हिन्दी": "hi", "ಹಿಂದಿ": "hi",
    "hinglish": "hi-en", "हिंग्लिश": "hi-en",
    "kannada": "kn", "कन्नड़": "kn", "कन्नडा": "kn", "ಕನ್ನಡ": "kn",
}
_LANGUAGE = "|".join(_LANGUAGE_NAMES)
_LANGUAGE_REQUEST = re.compile(
    rf"(?:please )?(?:(?:can you |could you |would you )?(?:please )?"
    rf"(?:switch(?: back)? to|speak(?: to me)?(?: in)?|talk(?: to me)?(?: in)?|"
    rf"continue(?: in)?|respond in|reply in|let'?s (?:speak|talk)(?: in)?) )?"
    rf"(?P<language>{_LANGUAGE})(?: please| only)?"
)
_NATIVE_LANGUAGE_REQUEST = re.compile(
    rf"(?:(?:mujhse|mere se|आप|मुझसे|ದಯವಿಟ್ಟು) )?(?P<language>{_LANGUAGE}) "
    rf"(?:(?:mein|me|में|ನಲ್ಲಿ|ದಲ್ಲಿ) )?"
    rf"(?:baat (?:karo|kariye|kar sakte hain)|bolo|boliye|बात (?:करो|करिए|कीजिए|कर सकते हैं)|"
    rf"बोलो|बोलिए|ಮಾತಾಡಿ|ಮಾತನಾಡಿ|ಮಾತಾಡು|ಮಾತನಾಡು)(?: please| प्लीज़| जी)?"
)


def requested_language(text: str) -> str | None:
    words = normalise(text)
    match = _LANGUAGE_REQUEST.fullmatch(words) or _NATIVE_LANGUAGE_REQUEST.fullmatch(words)
    return _LANGUAGE_NAMES[match["language"]] if match else None


def mic_check(text: str) -> bool:
    return bool(_MIC_CHECK.fullmatch(normalise(text)))


def requests_interpreter(text: str) -> bool:
    return bool(_INTERPRETER.fullmatch(normalise(text)))


def requests_appointment_change(text: str) -> bool:
    return bool(_APPOINTMENT_CHANGE.search(normalise(text)))


def simple_reply(text: str, lang: str, state: str) -> str | None:
    if mic_check(text):
        return pick(HEARD_YOU, lang) + " " + pick(ASK_WHAT, lang)
    if state in {"CONTACT", "INFO_ONLY"}:
        return booking_opening(text, lang)
    return None



def booking_department(text: str) -> tuple[str, str] | None:
    match = re.fullmatch(rf"(?:(?:in|for) )?(?P<department>{_DEPT})(?: department)?"
                         r"(?: for (?P<reason>[^?!]+))?", normalise(text))
    if not match or "?" in text:
        return None
    return _DEPARTMENTS[match["department"]], match["reason"] or "Appointment requested"

def direction_department(text: str) -> str | None:
    match = _DIRECTIONS.fullmatch(normalise(text))
    if match:
        return _DEPARTMENTS[next(name for name in match.groups() if name)]
    return None


def doctor_search(text: str) -> dict[str, str] | None:
    words = normalise(text)
    match = _DOCTOR_SEARCH.fullmatch(words) or _SPECIALIST.fullmatch(words)
    if match:
        terms = match.groupdict()
        department = _DEPARTMENTS[terms["department"]] if "department" in terms else _SPECIALISTS[terms["role"]]
        return {"department_id": department, "gender": "female" if terms["gender"] in {"woman", "female"} else "male"}
    return None


_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "सोमवार": 0, "मंगलवार": 1, "बुधवार": 2, "गुरुवार": 3, "शुक्रवार": 4, "शनिवार": 5, "रविवार": 6,
    "ಸೋಮವಾರ": 0, "ಮಂಗಳವಾರ": 1, "ಬುಧವಾರ": 2, "ಗುರುವಾರ": 3, "ಶುಕ್ರವಾರ": 4, "ಶನಿವಾರ": 5, "ಭಾನುವಾರ": 6,
}
_RELATIVE_DAYS = {
    "today": 0, "आज": 0, "aaj": 0, "ಇಂದು": 0, "ivattu": 0,
    "tomorrow": 1, "कल": 1, "kal": 1, "ನಾಳೆ": 1, "naale": 1, "nale": 1,
    "day after tomorrow": 2, "the day after tomorrow": 2, "परसों": 2, "ನಾಡಿದ್ದು": 2,
}
_PERIODS = {
    "morning": "morning", "subah": "morning", "सुबह": "morning", "ಬೆಳಿಗ್ಗೆ": "morning", "belagge": "morning",
    "afternoon": "afternoon", "dopahar": "afternoon", "दोपहर": "afternoon", "ಮಧ್ಯಾಹ್ನ": "afternoon",
    "evening": "evening", "shaam": "evening", "शाम": "evening", "ಸಂಜೆ": "evening", "sanje": "evening",
    "any time": None,
}
_DAY = "|".join((*_RELATIVE_DAYS, *_WEEKDAYS))
_PERIOD = "|".join(_PERIODS)
_CORRECTION = re.compile(r"^(?:(?:actually|instead|no|sorry|rather|नहीं|nahi|illa|ಇಲ್ಲ) )+(?=.)")
_DATE_AND_TIME = re.compile(rf"(?:(?:on|for) )?(?P<day>{_DAY})(?: (?P<period>{_PERIOD}))?"
                            rf"|(?P<period_first>{_PERIOD}) (?:on )?(?P<day_last>{_DAY})"
                            rf"|(?:in the )?(?P<period_only>{_PERIOD})")
_BOOKING_DETAILS = re.compile(rf"(?:.+? appointment (?:in |with |for )?|.+? (?:in|for) )"
                              rf"(?P<department>{_DEPT})(?: department)?(?: (?P<when>.+))?")


def _preference_words(text: str) -> str:
    words = normalise(text).removesuffix(" please").removesuffix(" instead")
    return re.sub(
        r"^(?:make it|can we do|could we do|how about|i prefer|i'd prefer|i would prefer|"
        r"do (?:i|you) have (?:anything|something|availability)(?: free| open)?(?: for| on)?) ",
        "", _CORRECTION.sub("", words),
    )


def slot_search(text: str, today: date, previous: dict[str, str] | None = None) -> dict[str, str] | None:
    words = _preference_words(text)
    match = _DATE_AND_TIME.fullmatch(words)
    if not match:
        return None
    day = match["day"] or match["day_last"]
    period = match["period"] or match["period_first"] or match["period_only"]
    if day in _RELATIVE_DAYS:
        target = today + timedelta(days=_RELATIVE_DAYS[day])
    elif day in _WEEKDAYS:
        target = today + timedelta(days=(_WEEKDAYS[day] - today.weekday()) % 7)
    elif previous:
        target = date.fromisoformat(previous["date_from"])
        if target < today:
            return None
    else:
        return None
    args = {"date_from": target.isoformat(), "date_to": target.isoformat()}
    part = _PERIODS[period] if period else (previous or {}).get("part_of_day")
    if part:
        args["part_of_day"] = part
    return args


def booking_details(text: str, today: date) -> tuple[str | None, dict[str, str] | None] | None:
    if not requests_booking(text):
        return None
    words = normalise(text)
    if match := _BOOKING_DETAILS.fullmatch(words):
        when = match["when"]
        return _DEPARTMENTS[match["department"]], slot_search(when, today) if when else None
    if match := re.fullmatch(r".+?\bappointment (.+)", words):
        if window := slot_search(match[1], today):
            return None, window
    return None


def slot_choice(text: str, slots: list[dict] | None = None) -> int | None:
    words = _preference_words(text)
    match = re.fullmatch(r"(?:(?:option|number|the|विकल्प|ऑप्शन|ಆಯ್ಕೆ) )?"
                         r"(one|two|three|first|second|third|1|2|3|पहला|दूसरा|तीसरा|ಮೊದಲ|ಎರಡನೇ|ಮೂರನೇ)"
                         r"(?: slot| one| वाला)?", words)
    if "?" in text:
        return None
    if not match:
        return offered_time_choice(text, slots) if slots else None
    return {"one": 0, "two": 1, "three": 2, "first": 0, "second": 1, "third": 2,
            "1": 0, "2": 1, "3": 2, "पहला": 0, "दूसरा": 1, "तीसरा": 2,
            "ಮೊದಲ": 0, "ಎರಡನೇ": 1, "ಮೂರನೇ": 2}[match[1]]


_HOURS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_MINUTES = {"oh five": 5, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "twenty five": 25,
            "thirty": 30, "thirty five": 35, "forty": 40, "forty five": 45, "fifty": 50, "fifty five": 55}
_SPOKEN_TIME = re.compile(
    rf"(?:(?:i'll take|i will take|i'll go with|i can do|the|at) )?"
    rf"(?P<hour>\d{{1,2}}|{'|'.join(_HOURS)})"
    rf"(?: (?P<minute>\d{{2}}|{'|'.join(_MINUTES)}|o'clock))?"
    r"(?: (?P<period>am|pm|a m|p m|in the morning|in the afternoon|in the evening))?"
    r"(?: slot| works(?: for me)?| sounds good| is fine)?"
)


def offered_time_choice(text: str, slots: list[dict]) -> int | None:
    """Select by time only when it identifies one of the actual options the caller heard."""
    words = _preference_words(text)
    match = _SPOKEN_TIME.fullmatch(words)
    if not match or "?" in text:
        return None
    hour_word, minute_word, period = match.groups()
    hour = int(hour_word) if hour_word.isdecimal() else _HOURS[hour_word]
    minute = int(minute_word) if minute_word and minute_word.isdecimal() else _MINUTES.get(minute_word, 0)
    if (period and not 1 <= hour <= 12) or hour > 23 or minute > 59:
        return None
    if period:
        hours = {hour % 12 + (0 if period in {"am", "a m", "in the morning"} else 12)}
    else:
        hours = {hour, (hour % 12) + 12} if 1 <= hour <= 12 else {hour}
        if hour == 12:
            hours.add(0)
    matched = []
    for index, slot in enumerate(slots):
        start = datetime.fromisoformat(slot["start"])
        if start.hour in hours and start.minute == minute:
            matched.append(index)
    return matched[0] if len(matched) == 1 else None


def acknowledge_window(window: dict[str, str], today: date, lang: str) -> str:
    day = date.fromisoformat(window["date_from"])
    when = day.strftime("%A %d %B").replace(" 0", " ")
    if day == today:
        when = "today"
    elif day == today + timedelta(days=1):
        when = "tomorrow"
    period = window.get("part_of_day")
    if period:
        when += f" {period}"
    return pick({
        "en": f"I’ll check {when} for you.",
        "hi-en": "ठीक है, उसी समय के लिए availability देखूँगा।",
        "hi": "ठीक है, उसी समय के लिए देखूँगा।",
        "kn": "ಸರಿ, ಆ ಸಮಯಕ್ಕೆ ಲಭ್ಯತೆ ನೋಡುತ್ತೇನೆ.",
    }, lang)


def declines_slot(text: str) -> bool:
    return normalise(text) in {"no", "no thanks", "no thank you", "nahi", "नहीं", "illa", "ಇಲ್ಲ"}


def slot_offer(slots: list[dict], lang: str, *, period: str | None = None) -> str:
    if not slots and period:
        return pick({
            "en": "Nothing's open around then. Would another time that day work?",
            "hi-en": "उस समय कोई slot नहीं है। उसी दिन कोई और समय चलेगा?",
            "hi": "उस समय कुछ खाली नहीं है। उसी दिन कोई और समय ठीक रहेगा?",
            "kn": "ಆ ಹೊತ್ತಿಗೆ ಸಮಯ ಖಾಲಿ ಇಲ್ಲ. ಅದೇ ದಿನ ಬೇರೆ ಸಮಯ ಸರಿಹೊಂದುತ್ತದೆಯೇ?",
        }, lang)
    if not slots:
        return pick({
            "en": "That day is full. What other day works for you?",
            "hi-en": "उस दिन कोई slot नहीं है। कौन-सा दूसरा दिन चलेगा?",
            "hi": "उस दिन कोई समय खाली नहीं है। कौन-सा दूसरा दिन ठीक रहेगा?",
            "kn": "ಆ ದಿನ ಸಮಯ ಖಾಲಿ ಇಲ್ಲ. ಬೇರೆ ಯಾವ ದಿನ ಸರಿಹೊಂದುತ್ತದೆ?",
        }, lang)
    dates_and_times = [slot["when"].partition(", ") for slot in slots]
    shared_day = dates_and_times[0][0] if all(sep and day == dates_and_times[0][0]
                                             for day, sep, _ in dates_and_times) else None
    if lang == "en" and shared_day:
        times = [time for _, _, time in dates_and_times]
        if len(slots) == 1:
            return f"I have {times[0]} with {slots[0]['doctor']} on {shared_day}. Would that work for you?"
        if len(slots) == 2 and times[0] != times[1]:
            a, b = slots
            if a["doctor"] == b["doctor"]:
                choices = f"{times[0]} or {times[1]} with {a['doctor']}"
            else:
                choices = f"{times[0]} with {a['doctor']}, or {times[1]} with {b['doctor']}"
            return f"On {shared_day}, I can offer {choices}. Which works better for you?"
    option = pick({
        "en": "Option {number}, {time} with {doctor}.",
        "hi-en": "Option {number}, {time} पर {doctor} के साथ।",
        "hi": "विकल्प {number}, {time} पर {doctor} के साथ।",
        "kn": "ಆಯ್ಕೆ {number}, {time}ಕ್ಕೆ {doctor} ಅವರ ಬಳಿ.",
    }, lang)
    options = [option.format(number=index, time=time if shared_day else slot["when"], doctor=slot["doctor"])
               for index, (slot, (_, _, time)) in enumerate(zip(slots, dates_and_times), 1)]
    if shared_day:
        options.insert(0, f"{shared_day}.")
    return " ".join(options) + " " + pick({
        "en": "Which works better for you?" if len(slots) > 1 else "Does that work for you?",
        "hi-en": "कौन-सा option ठीक रहेगा?" if len(slots) > 1 else "यह समय चलेगा?",
        "hi": "आपको कौन-सा समय ठीक लगेगा?" if len(slots) > 1 else "यह समय ठीक है?",
        "kn": "ಯಾವ ಸಮಯ ನಿಮಗೆ ಸರಿಹೊಂದುತ್ತದೆ?" if len(slots) > 1 else "ಈ ಸಮಯ ಸರಿಹೊಂದುತ್ತದೆಯೇ?",
    }, lang)



LANGUAGE_ACK = {
    "en": "Of course. We can speak in English.",
    "hi-en": "ज़रूर। हम Hinglish में बात कर सकते हैं।",
    "hi": "बिल्कुल, हम हिंदी में बात करेंगे।",
    "kn": "ಖಂಡಿತ, ಕನ್ನಡದಲ್ಲಿ ಮಾತಾಡೋಣ.",
}

HEARD_YOU = {
    "en": "Yes, I can hear you.",
    "hi-en": "जी, आपकी आवाज़ आ रही है।",
    "hi": "जी, आपकी आवाज़ आ रही है।",
    "kn": "ಹೌದು, ನಿಮ್ಮ ಮಾತು ಕೇಳಿಸುತ್ತಿದೆ.",
}
ASK_WHAT = {
    "en": "How can I help?",
    "hi-en": "बताइए, कैसे मदद करूँ?",
    "hi": "बताइए, कैसे मदद करूँ?",
    "kn": "ಹೇಳಿ, ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?",
}
CLARIFY_REQUEST = {
    "en": "I can help with appointments and hospital information. What would you like help with?",
    "hi-en": "मैं appointment और hospital की जानकारी में मदद कर सकता हूँ। आपको किसमें मदद चाहिए?",
    "hi": "मैं अपॉइंटमेंट और अस्पताल की जानकारी में मदद कर सकता हूँ। आपको किसमें मदद चाहिए?",
    "kn": "ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಮತ್ತು ಆಸ್ಪತ್ರೆಯ ಮಾಹಿತಿಗೆ ನಾನು ಸಹಾಯ ಮಾಡಬಹುದು. ನಿಮಗೆ ಯಾವುದರಲ್ಲಿ ಸಹಾಯ ಬೇಕು?",
}
CHANGE_WITH_STAFF = {
    "en": "The front desk can help change that appointment. Say staff if you'd like me to connect you.",
    "hi-en": "Appointment बदलने में front desk मदद कर सकता है। उनसे बात करनी है तो staff बोलिए।",
    "hi": "अपॉइंटमेंट बदलने में रिसेप्शन मदद कर सकता है। उनसे बात करनी है तो स्टाफ बोलिए।",
    "kn": "ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಬದಲಿಸಲು ಸ್ವಾಗತ ಕಚೇರಿಯವರು ಸಹಾಯ ಮಾಡುತ್ತಾರೆ. ಅವರೊಂದಿಗೆ ಮಾತನಾಡಲು ಸ್ಟಾಫ್ ಎಂದು ಹೇಳಿ.",
}
ASK_CODE = {
    "en": "Could you read the six-digit code we sent to your mobile?",
    "hi-en": "Mobile पर भेजा हुआ छह अंकों का code बताएँगे?",
    "hi": "मोबाइल पर भेजा हुआ छह अंकों का कोड बताएँगे?",
    "kn": "ಮೊಬೈಲ್‌ಗೆ ಕಳಿಸಿದ ಆರು ಅಂಕಿಗಳ ಕೋಡ್ ಹೇಳುತ್ತೀರಾ?",
}
CONFIRM_OR_CHANGE = {
    "en": "Would you like that time, or should I check another day?",
    "hi-en": "यह time चलेगा, या किसी और दिन देखूँ?",
    "hi": "यह समय ठीक है, या किसी और दिन देखूँ?",
    "kn": "ಆ ಸಮಯ ಅನುಕೂಲವೇ, ಅಥವಾ ಬೇರೆ ದಿನ ನೋಡಲೇ?",
}
ASK_DEPARTMENT = {
    "en": "Which doctor or department would you like to see?",
    "hi-en": "किस doctor या department में जाना है?",
    "hi": "किस डॉक्टर या विभाग में दिखाना है?",
    "kn": "ಯಾವ ವೈದ್ಯರನ್ನು ಅಥವಾ ವಿಭಾಗವನ್ನು ಭೇಟಿ ಮಾಡಬೇಕು?",
}
ASK_TIME = {
    "en": "What day works for you?",
    "hi-en": "कौन-सा दिन ठीक रहेगा?",
    "hi": "कौन-सा दिन ठीक रहेगा?",
    "kn": "ಯಾವ ದಿನ ನಿಮಗೆ ಅನುಕೂಲ?",
}
SLOTS_UNAVAILABLE = {
    "en": "I couldn't check the schedule just now. Would you like me to try again?",
    "hi-en": "अभी schedule नहीं खुला। फिर से देखूँ?",
    "hi": "अभी समय-सूची नहीं खुली। फिर से देखूँ?",
    "kn": "ಈಗ ವೇಳಾಪಟ್ಟಿ ತೆರೆಯಲಿಲ್ಲ. ಮತ್ತೊಮ್ಮೆ ನೋಡಲೇ?",
}
SLOT_GONE = {
    "en": "That time is no longer available. What other time would work for you?",
    "hi-en": "वह slot अब खाली नहीं है। और कौन-सा समय चलेगा?",
    "hi": "वह समय अब खाली नहीं है। और कौन-सा समय ठीक रहेगा?",
    "kn": "ಆ ಸಮಯ ಈಗ ಖಾಲಿ ಇಲ್ಲ. ಬೇರೆ ಯಾವ ಸಮಯ ಅನುಕೂಲ?",
}
BOOKED_DETAIL = {
    "en": "You're booked. {details}.",
    "hi-en": "आपकी appointment हो गई है। {details}।",
    "hi": "आपकी अपॉइंटमेंट तय हो गई है। {details}।",
    "kn": "ನಿಮ್ಮ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಖಚಿತವಾಗಿದೆ. {details}.",
}
INTAKE_REPLIES = {
    "verified": {
        "en": "I've found your record. " + ASK_DEPARTMENT["en"],
        "hi-en": "आपका record मिल गया। " + ASK_DEPARTMENT["hi-en"],
        "hi": "आपका रिकॉर्ड मिल गया। " + ASK_DEPARTMENT["hi"],
        "kn": "ನಿಮ್ಮ ದಾಖಲೆ ಸಿಕ್ಕಿತು. " + ASK_DEPARTMENT["kn"],
    },
    "registered": {
        "en": "You’re registered. " + ASK_DEPARTMENT["en"],
        "hi-en": "आपकी registration हो गई। " + ASK_DEPARTMENT["hi-en"],
        "hi": "आपका पंजीकरण हो गया। " + ASK_DEPARTMENT["hi"],
        "kn": "ನಿಮ್ಮ ನೋಂದಣಿ ಆಯಿತು. " + ASK_DEPARTMENT["kn"],
    },
    "otp_sent": {
        "en": "I've sent a six-digit code to your mobile. Could you read it to me when it arrives?",
        "hi-en": "आपके mobile पर छह अंकों का code भेजा है। आते ही बता दीजिए।",
        "hi": "आपके मोबाइल पर छह अंकों का कोड भेजा है। आते ही बता दीजिए।",
        "kn": "ನಿಮ್ಮ ಮೊಬೈಲ್‌ಗೆ ಆರು ಅಂಕಿಯ ಕೋಡ್ ಕಳಿಸಿದ್ದೇನೆ. ಬಂದಾಗ ಓದಿ ಹೇಳಿ.",
    },
    "already_registered": {
        "en": "It looks like you've been here before. What's your date of birth?",
        "hi-en": "लगता है आप पहले भी यहाँ आए हैं। आपकी date of birth क्या है?",
        "hi": "लगता है आप पहले भी यहाँ आए हैं। आपकी जन्मतिथि क्या है?",
        "kn": "ನೀವು ಮೊದಲು ಇಲ್ಲಿಗೆ ಬಂದಿದ್ದೀರಿ ಅನಿಸುತ್ತಿದೆ. ನಿಮ್ಮ ಹುಟ್ಟಿದ ದಿನಾಂಕ ಏನು?",
    },
    "otp_incorrect": {
        "en": "That code didn't match. Could you read the six digits again?",
        "hi-en": "वह code नहीं मिला। छह अंक फिर से बताएँगे?",
        "hi": "वह कोड नहीं मिला। छह अंक फिर से बताएँगे?",
        "kn": "ಆ ಕೋಡ್ ಹೊಂದಿಕೆಯಾಗಲಿಲ್ಲ. ಆರು ಅಂಕಿಗಳನ್ನು ಮತ್ತೆ ಹೇಳುತ್ತೀರಾ?",
    },
    "verification_failed": {
        "en": "I couldn't find a match. Could you say your full name and date of birth together?",
        "hi-en": "कोई record मेल नहीं खाया। अपना पूरा नाम और date of birth साथ में बताएँगे?",
        "hi": "कोई रिकॉर्ड मेल नहीं खाया। अपना पूरा नाम और जन्मतिथि साथ में बताएँगे?",
        "kn": "ಹೊಂದುವ ದಾಖಲೆ ಸಿಗಲಿಲ್ಲ. ನಿಮ್ಮ ಪೂರ್ಣ ಹೆಸರು ಮತ್ತು ಹುಟ್ಟಿದ ದಿನಾಂಕ ಒಟ್ಟಿಗೆ ಹೇಳುತ್ತೀರಾ?",
    },
    "lookup_unavailable": {
        "en": "I couldn't pull that up. Would you like to speak to the front desk?",
        "hi-en": "अभी जानकारी नहीं खुली। Front desk से बात करना चाहेंगे?",
        "hi": "अभी जानकारी नहीं खुली। रिसेप्शन से बात करना चाहेंगे?",
        "kn": "ಈಗ ಮಾಹಿತಿ ತೆರೆಯಲಿಲ್ಲ. ಸ್ವಾಗತ ಕಚೇರಿಯ ಸಿಬ್ಬಂದಿಯೊಂದಿಗೆ ಮಾತನಾಡುತ್ತೀರಾ?",
    },
    "booking_pending": {
        "en": "The front desk needs to check your earlier booking before I start another.",
        "hi-en": "नई booking से पहले front desk को पिछली booking देखनी होगी।",
        "hi": "नई अपॉइंटमेंट से पहले रिसेप्शन को पिछली बुकिंग देखनी होगी।",
        "kn": "ಇನ್ನೊಂದು ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಮಾಡುವ ಮೊದಲು ಸಿಬ್ಬಂದಿ ಹಿಂದಿನ ಬುಕಿಂಗ್ ಪರಿಶೀಲಿಸಬೇಕು.",
    },
    "booking_unavailable": {
        "en": "I couldn't start that booking. Would you like the front desk to help?",
        "hi-en": "अभी booking शुरू नहीं हुई। Front desk की मदद चाहिए?",
        "hi": "अभी बुकिंग शुरू नहीं हुई। रिसेप्शन की मदद चाहिए?",
        "kn": "ಈಗ ಬುಕಿಂಗ್ ಆರಂಭವಾಗಲಿಲ್ಲ. ಸಿಬ್ಬಂದಿಯ ಸಹಾಯ ಬೇಕೇ?",
    },
}

BOOKING_UNCLEAR = {
    "en": "I couldn't confirm the booking. Please check with our front desk before trying again.",
    "hi-en": "मैं बुकिंग confirm नहीं कर पाया। दोबारा कोशिश करने से पहले front desk से पूछ लीजिए।",
    "hi": "मैं बुकिंग की पुष्टि नहीं कर पाया। दोबारा कोशिश करने से पहले रिसेप्शन से पूछ लीजिए।",
    "kn": "ಬುಕಿಂಗ್ ಖಚಿತಪಡಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸುವ ಮೊದಲು ಸ್ವಾಗತ ಕಚೇರಿಯಲ್ಲಿ ವಿಚಾರಿಸಿ.",
}


ANOTHER_TIME = {
    "en": "I released that time. What other day or time would work for you?",
    "hi-en": "मैंने उस slot को छोड़ दिया है। दूसरा कौन-सा दिन या समय चलेगा?",
    "hi": "मैंने उस समय को छोड़ दिया है। कौन-सा दूसरा दिन या समय ठीक रहेगा?",
    "kn": "ಆ ಸಮಯವನ್ನು ಬಿಟ್ಟಿದ್ದೇನೆ. ಬೇರೆ ಯಾವ ದಿನ ಅಥವಾ ಸಮಯ ಅನುಕೂಲ?",
}
