import pytest

from safety.conversation import ConversationSafety


@pytest.mark.parametrize(("first", "later"), [
    ("I feel a little dizzy.", "It's getting worse."),
    ("Mujhe chakkar aa rahe hain.", "Ab aur zyada ho rahe hain."),
    ("मुझे चक्कर आ रहे हैं।", "अब और ज्यादा हो रहे हैं।"),
    ("ನನಗೆ ತಲೆ ತಿರುಗುತ್ತಿದೆ.", "ಈಗ ಇನ್ನೂ ಕೆಟ್ಟ ಆಗುತ್ತಿದೆ."),
])
def test_later_worsening_uses_prior_turn(first, later):
    call = ConversationSafety()
    assert call.observe(first) is None
    evidence = call.observe(later)
    assert evidence.reason == "reported_worsening"
    assert evidence.symptom_turns == 1
    assert call.observe(later) is None


def test_repeated_requests_for_help_after_symptom():
    call = ConversationSafety()
    assert call.observe("I'm dizzy and I need help.") is None
    assert call.observe("Please help me.").reason == "repeated_help_after_symptom"


def test_audio_emotion_needs_corroborating_context():
    call = ConversationSafety()
    assert call.observe("Please help me book my appointment", vocal_fear=True) is None
    assert call.observe("I'm in pain.", vocal_fear=True) is None
    evidence = call.observe("I'm still in pain.", vocal_fear=True)
    assert evidence.reason == "vocal_fear_with_symptoms"
    assert evidence.emotion_supported


def test_negation_administrative_and_expired_context():
    call = ConversationSafety()
    assert call.observe("I'm a bit dizzy.") is None
    assert call.observe("My billing issue is getting worse.") is None
    assert call.observe("It's not getting worse. I feel better.") is None
    assert call.observe("What are the visiting hours?") is None
    assert call.observe("It's getting worse.") is None
