"""Measure first spoken audio in LiveKit using the same clip for both dialogue models."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter
import wave

from dotenv import load_dotenv
import httpx
from livekit import rtc
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CLIP = ROOT / "dashboard/static/audio/dialogue-demo.wav"
RATE = 16000
FRAME_SIZE = RATE // 50


async def play_fixture(source: rtc.AudioSource, path: Path) -> float:
    with wave.open(str(path), "rb") as fixture:
        pcm = fixture.readframes(fixture.getnframes())
    last_speech = np.flatnonzero(np.abs(np.frombuffer(pcm, dtype="<i2").astype(np.int32)) > 100)[-1]
    trailing_seconds = (len(pcm) // 2 - last_speech - 1) / RATE
    for offset in range(0, len(pcm), FRAME_SIZE * 2):
        data = pcm[offset:offset + FRAME_SIZE * 2]
        await source.capture_frame(rtc.AudioFrame(data, RATE, 1, len(data) // 2))
    await source.wait_for_playout()
    return perf_counter() - trailing_seconds


async def trial(api: httpx.AsyncClient, provider: str):
    response = await api.post(f"voice/dialogue-{provider}")
    grant = response.raise_for_status().json()
    room = rtc.Room()
    ready = asyncio.Event()
    first_audio = asyncio.get_running_loop().create_future()
    result = asyncio.get_running_loop().create_future()
    audio_tasks = []

    @room.on("data_received")
    def receive(packet):
        if packet.topic != "dialogue-demo" or packet.participant is None:
            return
        data = json.loads(packet.data)
        if data["status"] == "ready":
            ready.set()
        elif not result.done():
            result.set_result(data)

    async def listen(track):
        stream = rtc.AudioStream(track, sample_rate=RATE, num_channels=1, frame_size_ms=20)
        try:
            async for event in stream:
                samples = np.asarray(event.frame.data, dtype=np.float32)
                if not first_audio.done() and np.sqrt(np.mean(samples ** 2)) > 100:
                    first_audio.set_result(perf_counter())
                    return
        finally:
            await stream.aclose()

    @room.on("track_subscribed")
    def subscribed(track, _publication, _participant):
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            audio_tasks.append(asyncio.create_task(listen(track)))

    try:
        await room.connect(grant["url"], grant["token"])
        await asyncio.wait_for(ready.wait(), 20)
        source = rtc.AudioSource(RATE, 1, queue_size_ms=100)
        track = rtc.LocalAudioTrack.create_audio_track("synthetic-question", source)
        await room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE, dtx=False)
        )
        await asyncio.sleep(0.35)
        call_end = await play_fixture(source, CLIP)
        outcome = await asyncio.wait_for(result, 28)
        if outcome["status"] != "answer":
            raise RuntimeError(f"{outcome['status']} ({outcome.get('code', 'audio mismatch')})")
        outcome["audible_ms"] = round((await asyncio.wait_for(first_audio, 15) - call_end) * 1000)
        return outcome
    finally:
        for task in audio_tasks:
            task.cancel()
        await asyncio.gather(*audio_tasks, return_exceptions=True)
        try:
            await room.disconnect()
        finally:
            await api.post(f"voice/room/{grant['room']}/hangup", json={"receipt": grant["receipt"]})


async def booking_trial(api: httpx.AsyncClient):
    from voice.dialogue_demo import BOOKING

    grant = (await api.post("voice/dialogue-booking")).raise_for_status().json()
    messages = asyncio.Queue()
    room = rtc.Room()

    @room.on("data_received")
    def receive(packet):
        if packet.topic == "dialogue-demo" and packet.participant is not None:
            messages.put_nowait(json.loads(packet.data))

    async def packet(expected):
        outcome = await asyncio.wait_for(messages.get(), 28)
        if outcome["status"] != expected:
            raise RuntimeError(f"Expected {expected}, received {outcome['status']}")
        return outcome

    try:
        await room.connect(grant["url"], grant["token"])
        ready = await packet("ready")
        source = rtc.AudioSource(RATE, 1, queue_size_ms=100)
        track = rtc.LocalAudioTrack.create_audio_track("synthetic-booking", source)
        await room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE, dtx=False)
        )
        await asyncio.sleep(0.35)
        await play_fixture(source, CLIP.with_name(f"{BOOKING[-1].clip}.wav"))
        await packet("unrecognized")
        print("Early confirmation ignored.", flush=True)
        for turn in BOOKING:
            assert ready["clip"] == turn.clip
            await play_fixture(source, CLIP.with_name(f"{turn.clip}.wav"))
            outcome = await packet("answer")
            assert outcome["text"] == turn.reply
            print(f"{turn.tool} · {outcome['backend']} · {outcome['model_ms']} ms · {outcome['text']}", flush=True)
            ready = await packet("complete" if turn is BOOKING[-1] else "ready")
    finally:
        try:
            await room.disconnect()
        finally:
            (await api.post(f"voice/room/{grant['room']}/hangup", json={"receipt": grant["receipt"]})).raise_for_status()


async def run(base: str, pairs: int, only: str | None):
    data = {"qwen": [], "nemotron": []}
    failures = 0
    async with httpx.AsyncClient(base_url=base, headers={"X-Staff-Key": os.environ["SAHAY_STAFF_KEY"]},
                                 timeout=15, trust_env=False) as api:
        if only == "booking":
            await booking_trial(api)
            return False
        for index in range(pairs):
            order = [only] if only else (list(data) if index % 2 == 0 else list(reversed(data)))
            for provider in order:
                try:
                    result = await trial(api, provider)
                except (TimeoutError, RuntimeError, httpx.HTTPError) as error:
                    failures += 1
                    print(f"{index + 1} {provider} FAILED {type(error).__name__} {error}", flush=True)
                    continue
                data[provider].append(result)
                print(f"{index + 1} {provider}/{result['backend']} audible {result['audible_ms']} ms "
                      f"tool {result['tool_ms']} ms model {result['model_ms']} ms · {result['text']}", flush=True)
    for provider, results in data.items():
        if results:
            print(f"{provider}: {len(results)}/{pairs} passed, median audible "
                  f"{median(r['audible_ms'] for r in results):.0f} ms, "
                  f"median model {median(r['model_ms'] for r in results):.0f} ms", flush=True)
    return failures != 0


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8170/console/api/")
    parser.add_argument("--pairs", default=3, type=int)
    parser.add_argument("--only", choices=("qwen", "nemotron", "booking"))
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    raise SystemExit(asyncio.run(run(args.base, args.pairs, args.only)))
