"""Optional on-device speech-emotion cue for a 16 kHz caller audio stream."""

from collections import deque
from pathlib import Path

import numpy as np

from .distress import FRAME_MS, SAMPLE_RATE


# Label ordering for the pinned wav2vec2-emotion-recognition ONNX export.
_FEAR = 3
_WINDOW_MS = 3200
_HOP_MS = 1600
FEAR_THRESHOLD = 0.80


class VocalEmotion:
    def __init__(self, model_path: str):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(Path(model_path).expanduser()), sess_options=options,
                                            providers=["CPUExecutionProvider"])

    def fear_score(self, samples: np.ndarray) -> float:
        waveform = samples.astype(np.float32) / 32768
        std = waveform.std()
        if std < 0.004:
            return 0.0
        waveform = (waveform - waveform.mean()) / (std + 1e-7)
        (result,) = self.session.run(["logits"], {"input_values": waveform[np.newaxis, :]})
        scores = np.exp(result[0] - result[0].max())
        return float(scores[_FEAR] / scores.sum())


class EmotionWindow:
    """Bound retained PCM and only offer inference on speech-containing windows."""

    def __init__(self):
        self.frames: deque[np.ndarray] = deque(maxlen=_WINDOW_MS // FRAME_MS)
        self.speaking: deque[bool] = deque(maxlen=self.frames.maxlen)
        self.frames_since_score = 0

    def feed(self, pcm: memoryview, speaking: bool, *, available: bool) -> np.ndarray | None:
        self.frames.append(np.frombuffer(pcm, dtype=np.int16).copy())
        self.speaking.append(speaking)
        self.frames_since_score += 1
        if (not available or len(self.frames) < self.frames.maxlen or
                self.frames_since_score < _HOP_MS // FRAME_MS or sum(self.speaking) < 20):
            return None
        self.frames_since_score = 0
        return np.concatenate(self.frames)[-_WINDOW_MS * SAMPLE_RATE // 1000:]
