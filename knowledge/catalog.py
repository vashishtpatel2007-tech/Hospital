"""Approved public policies for the fictional Sunrise hospital."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import logging
import os
from pathlib import Path
import re
import unicodedata

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger(__name__)
DEFAULT_SOURCE = Path(__file__).with_name("hospital_policies.yaml")


@dataclass(frozen=True)
class Policy:
    id: str
    title: str
    pattern: str
    en: str
    hinglish: str
    hi: str
    kn: str
    aliases: tuple[str, ...]
    revision: str

    def answer(self, language: str) -> str:
        return {"hi-en": self.hinglish, "hi": self.hi, "kn": self.kn}.get(language, self.en)


PREP = re.compile(r"fasting|\bfast\b|test prep|prepare for|eat before|khaali pet|khali pet|खाली पेट|ಉಪವಾಸ", re.I)
GAP = {
    "en": "I don't have an approved instruction for that test. Please confirm with the hospital desk before changing what you eat, drink, or take.",
    "hi-en": "Is test ke liye mere paas approved instructions nahi hain. Khane, peene ya dawa mein badlav se pehle hospital desk se confirm kijiye.",
    "hi": "इस टेस्ट के लिए मेरे पास मंज़ूर निर्देश नहीं हैं। खाने, पीने या दवा में बदलाव से पहले अस्पताल के डेस्क से पुष्टि करें।",
    "kn": "ಈ ಪರೀಕ್ಷೆಗೆ ನನ್ನ ಬಳಿ ಅನುಮೋದಿತ ಸೂಚನೆ ಇಲ್ಲ. ಆಹಾರ, ಪಾನೀಯ ಅಥವಾ ಔಷಧ ಬದಲಿಸುವ ಮುನ್ನ ಆಸ್ಪತ್ರೆಯ ಡೆಸ್ಕ್‌ನಲ್ಲಿ ಖಚಿತಪಡಿಸಿಕೊಳ್ಳಿ.",
}


class PolicyEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)

    id: str = Field(pattern=r"^[A-Z0-9-]{1,40}$")
    title: str = Field(min_length=1, max_length=160)
    pattern: str = Field(min_length=1, max_length=600)
    en: str = Field(min_length=1, max_length=1200)
    hinglish: str = Field(min_length=1, max_length=1200)
    hi: str = Field(min_length=1, max_length=1200)
    kn: str = Field(min_length=1, max_length=1200)
    aliases: tuple[str, ...] = Field(default=(), max_length=30)


class PolicyDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policies: list[PolicyEntry] = Field(max_length=200)


@lru_cache(maxsize=4)
def _parse(content: bytes) -> tuple[Policy, ...]:
    try:
        entries = PolicyDocument.model_validate(yaml.safe_load(content)).policies
        if len({item.id for item in entries}) != len(entries):
            raise ValueError("Duplicate policy IDs")
        for item in entries:
            pattern = re.compile(item.pattern, re.I)
            if pattern.search("") or any(len(alias) > 160 or not _normalize(alias) for alias in item.aliases):
                raise ValueError("Invalid policy search terms")
        return tuple(Policy(**item.model_dump(), revision=sha256(item.model_dump_json().encode()).hexdigest()[:12])
                     for item in entries)
    except (ValidationError, ValueError, UnicodeError, yaml.YAMLError, re.error):
        log.error("Hospital knowledge file is invalid. Policy answers are unavailable.")
        return ()


def all_policies() -> tuple[Policy, ...]:
    path = Path(os.getenv("SAHAY_POLICY_FILE") or DEFAULT_SOURCE)
    try:
        with path.open("rb") as file:
            content = file.read(262145)
        if len(content) > 262144:
            log.error("Hospital knowledge file exceeds 256 KiB.")
            return ()
        return _parse(content)
    except OSError:
        log.error("Hospital knowledge file could not be read.")
        return ()


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join("".join(char if unicodedata.category(char)[0] in "LMN" else " " for char in value).split())


def lookup(question: str) -> Policy | None:
    text = _normalize(question)
    if not text:
        return None
    matches = []
    for policy in all_policies():
        pattern = re.search(policy.pattern, question, re.I)
        alias = max((len(phrase.split()) for term in (*policy.aliases, policy.title)
                     if (phrase := _normalize(term)) and f" {phrase} " in f" {text} "), default=0)
        if pattern or alias:
            matches.append((max(len(pattern[0].split()) if pattern else 0, alias), policy))
    matches.sort(key=lambda match: match[0], reverse=True)
    if matches and (len(matches) == 1 or matches[0][0] > matches[1][0]):
        return matches[0][1]
    return None
