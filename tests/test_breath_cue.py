"""Treat the shipped clip pair as a regression fixture for the audio demo."""
from pathlib import Path
import wave

from voice.briefing import nurse_briefing
from voice.distress import BreathCue, FRAME_SAMPLES, SAMPLE_RATE


def detect(path):
    detector = BreathCue()
    evidence = None
    with wave.open(str(path), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, SAMPLE_RATE)
        while frame := wav.readframes(FRAME_SAMPLES):
            evidence = evidence or detector.feed(memoryview(frame))
    return evidence


def test_demo_audio_pair_routes_only_breathless_delivery():
    assets = Path(__file__).resolve().parents[1] / "dashboard" / "static" / "audio"
    assert detect(assets / "calm.wav") is None
    assert detect(assets / "breathless.wav").breath_events == 2


def test_acoustic_briefing_describes_the_cue_without_diagnosing():
    line = nurse_briefing(acoustic=True, appointment=True, language="en", verified=False)
    assert "breath-like sounds" in line and "mentioned an appointment" in line
    assert "108" not in line and "emergency" not in line
