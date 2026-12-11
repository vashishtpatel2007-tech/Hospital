"""Local, opt-in capture of the agent's outbound speech for a synthetic QA call."""

import json
import os
from pathlib import Path
from time import monotonic
import wave

from livekit.agents.voice import io

log_dir = Path(__file__).resolve().parents[1] / "recordings" / "voice-review"


class VoiceReview(io.AudioOutput):
    def __init__(self, output, room: str):
        super().__init__(label="VoiceReview", next_in_chain=output, sample_rate=output.sample_rate,
                         capabilities=io.AudioOutputCapabilities(pause=True))
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.folder = log_dir / room
        self.folder.mkdir(mode=0o700)
        self.events = (self.folder / "replies.jsonl").open("x", encoding="utf-8")
        os.chmod(self.events.name, 0o600)
        self.started = monotonic()
        self.audio = None
        self.audio_file = None
        self.frames = 0
        self.on("playback_finished", self.played)

    def event(self, kind: str, **data):
        if self.events.closed:
            return
        self.events.write(json.dumps({"ms": round((monotonic() - self.started) * 1000),
                                      "kind": kind, **data}, ensure_ascii=False) + "\n")
        self.events.flush()

    def played(self, event):
        self.event("playback", seconds=event.playback_position, interrupted=event.interrupted)

    async def capture_frame(self, frame):
        await super().capture_frame(frame)
        await self.next_in_chain.capture_frame(frame)
        if self.events.closed or self.frames >= frame.sample_rate * 900:
            return
        if self.audio is None:
            self.audio_file = (self.folder / "agent.wav").open("xb")
            os.chmod(self.audio_file.name, 0o600)
            self.audio = wave.open(self.audio_file, "wb")
            self.audio.setparams((frame.num_channels, 2, frame.sample_rate, 0, "NONE", "not compressed"))
        self.audio.writeframesraw(bytes(frame.data))
        self.frames += frame.samples_per_channel

    def flush(self):
        super().flush()
        self.next_in_chain.flush()

    def clear_buffer(self):
        self.next_in_chain.clear_buffer()

    def finish(self):
        if self.events.closed:
            return
        self.event("finished")
        self.events.close()
        if self.audio:
            self.audio.close()
            self.audio_file.close()
