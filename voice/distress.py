"""Demo breath-cue detector for a single caller's 16 kHz mono microphone stream.

This detects repeated breath-like audio between voiced fragments. It does not
estimate respiration, diagnose distress, or classify an emergency.
"""
from collections import deque
from dataclasses import dataclass

import numpy as np


SAMPLE_RATE = 16000
FRAME_MS = 40
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
_ROLLING_FRAMES = 8000 // FRAME_MS
_WINDOW = np.hanning(FRAME_SAMPLES)
_FREQS = np.fft.rfftfreq(FRAME_SAMPLES, 1 / SAMPLE_RATE)
_BREATH_BAND = (_FREQS >= 350) & (_FREQS <= 3500)
_HISS_BAND = _FREQS > 4000


@dataclass(frozen=True)
class BreathEvidence:
    breath_events: int
    voiced_ms: int


def frame_kind(samples: np.ndarray) -> str:
    """Describe the shape of a frame using energy, periodicity, and band balance."""
    signal = samples.astype(np.float32)
    signal -= signal.mean()
    if float(np.dot(signal, signal)) / FRAME_SAMPLES < 90 ** 2:
        return "quiet"
    weighted = signal * _WINDOW
    correlation = np.correlate(weighted, weighted, mode="full")[FRAME_SAMPLES - 1:]
    if np.max(correlation[40:205]) > 0.56 * correlation[0]:
        return "voiced"
    spectrum = abs(np.fft.rfft(weighted)) ** 2
    band_power = spectrum.sum()
    if spectrum[_BREATH_BAND].sum() >= 0.65 * band_power and spectrum[_HISS_BAND].sum() < 0.28 * band_power:
        return "breath_like"
    return "other"


class BreathCue:
    def __init__(self):
        self._frame = 0
        self._tail = np.empty(0, dtype=np.int16)
        self._voiced: deque[int] = deque()
        self._breaths: deque[int] = deque()
        self._breath_run = 0
        self._previous = "other"

    def feed(self, pcm: memoryview) -> BreathEvidence | None:
        """Accept resampled microphone frames. Retain event times and a partial frame only."""
        samples = np.frombuffer(pcm, dtype=np.int16)
        if self._tail.size:
            samples = np.concatenate((self._tail, samples))
        end = samples.size - samples.size % FRAME_SAMPLES
        self._tail = samples[end:].copy()
        evidence = None
        for offset in range(0, end, FRAME_SAMPLES):
            self._frame += 1
            kind = frame_kind(samples[offset:offset + FRAME_SAMPLES])
            if kind == "voiced":
                self._voiced.append(self._frame)
            if kind == "breath_like" and (self._previous == "quiet" or self._breath_run):
                self._breath_run += 1
            else:
                if 7 <= self._breath_run <= 24:
                    self._breaths.append(self._frame)
                self._breath_run = 0
            self._previous = kind

            for events in (self._breaths, self._voiced):
                while events and self._frame - events[0] >= _ROLLING_FRAMES:
                    events.popleft()
            if len(self._breaths) >= 2 and len(self._voiced) >= 7:
                evidence = BreathEvidence(len(self._breaths), len(self._voiced) * FRAME_MS)
        return evidence
