"""Send a synthetic WAV to the configured realtime recognizer and check for early partials."""
import argparse
import asyncio
from pathlib import Path
from time import perf_counter
import wave

from aiohttp import ClientSession
from livekit import rtc
from livekit.agents.stt import SpeechEventType

from voice.worker import make_recognizer


async def check(path: Path):
    with wave.open(str(path), "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 16000:
            raise SystemExit("Use a 16 kHz, 16-bit PCM, mono WAV.")
        if not 2 <= wav.getnframes() / wav.getframerate() <= 25:
            raise SystemExit("Choose a synthetic sample between 2 and 25 seconds.")
        pcm = wav.readframes(wav.getnframes())
    started = perf_counter()
    last_frame = None
    first_partial = None
    first_final = None
    async with ClientSession() as http:
        recognizer = make_recognizer(http_session=http)
        async with recognizer.stream() as stream:

            async def send():
                nonlocal last_frame
                for offset in range(0, len(pcm), 640):  # 20 ms of 16 kHz PCM
                    data = pcm[offset:offset + 640]
                    stream.push_frame(rtc.AudioFrame(data, 16000, 1, len(data) // 2))
                    await asyncio.sleep(0.02)
                last_frame = perf_counter()
                for _ in range(75):  # let the server's VAD close the turn
                    stream.push_frame(rtc.AudioFrame(bytes(640), 16000, 1, 320))
                    await asyncio.sleep(0.02)
                stream.end_input()

            async def receive():
                nonlocal first_partial, first_final
                async for event in stream:
                    if not event.alternatives or not event.alternatives[0].text.strip():
                        continue
                    if event.type == SpeechEventType.INTERIM_TRANSCRIPT and first_partial is None:
                        first_partial = perf_counter()
                    if event.type == SpeechEventType.FINAL_TRANSCRIPT and first_final is None:
                        first_final = perf_counter()

            async with asyncio.timeout(40), asyncio.TaskGroup() as group:
                group.create_task(send())
                group.create_task(receive())
        await recognizer.aclose()
    for label, value in (("first partial", first_partial), ("audio end", last_frame), ("first final", first_final)):
        print(f"{label}: {round((value - started) * 1000)} ms" if value is not None else f"{label}: missing")
    if first_partial is None or first_final is None or first_partial >= last_frame:
        raise SystemExit("Realtime gate failed. Need a nonempty partial before the sample finishes.")
    print("PASS: nonempty interim before sample end, then a final. Transcript omitted.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path, help="Consented teammate or synthetic audio only")
    args = parser.parse_args()
    asyncio.run(check(args.wav))
