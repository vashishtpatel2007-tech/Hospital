"""Offline macOS speech for demo continuity during a Sarvam outage."""

import asyncio
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import wave

from livekit.agents import APIConnectionError, APIConnectOptions, tts
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS


_VOICES = {"en-IN": "Rishi", "hi-IN": "Lekha"}


class MacTTS(tts.TTS):
    def __init__(self, language: str):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=24000, num_channels=1)
        self.language = language

    def synthesize(self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS):
        return MacSpeech(tts=self, input_text=text, conn_options=conn_options, voice=_VOICES.get(self.language))


class MacSpeech(tts.ChunkedStream):
    def __init__(self, *, tts: MacTTS, input_text: str, conn_options: APIConnectOptions, voice: str | None):
        super().__init__(tts=tts, input_text=input_text, conn_options=conn_options)
        self.voice = voice

    async def _run(self, output_emitter: tts.AudioEmitter):
        if not self.voice:
            raise APIConnectionError("No offline voice is configured for this language", retryable=False)
        with TemporaryDirectory(prefix="sahay-tts-") as directory:
            path = Path(directory) / "reply.wav"
            process = await asyncio.create_subprocess_exec(
                "/usr/bin/say", "-v", self.voice, "-r", "165", "-f", "-", "--file-format=WAVE",
                "--data-format=LEI16@24000", "-o", str(path), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                text = self.input_text.replace("[[", "").replace("]]", "")
                await asyncio.wait_for(process.communicate(text.encode("utf-8")), timeout=7)
            finally:
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
            if process.returncode or not path.is_file():
                raise APIConnectionError("Offline speech synthesis failed", retryable=False)
            with wave.open(str(path), "rb") as wav:
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (24000, 1, 2):
                    raise APIConnectionError("Offline speech returned unsupported PCM", retryable=False)
                pcm = wav.readframes(wav.getnframes())
        if not pcm:
            raise APIConnectionError("Offline speech returned no audio", retryable=False)
        output_emitter.initialize(request_id=uuid4().hex, sample_rate=24000, num_channels=1, mime_type="audio/pcm")
        output_emitter.push(pcm)

