"""Synthesize a short handoff for the authorized staff participant only."""
import asyncio
from contextlib import suppress
from datetime import timedelta
from uuid import uuid4

from livekit import api, rtc

from safety.lexicon import normalise


LANGUAGE_NAMES = {"en": "English", "hi": "Hindi", "hi-en": "Hinglish", "kn": "Kannada"}
BRIEFING_TRACK = "nurse-briefing"


def appointment_intent(text: str) -> bool:
    words = set(normalise(text).split())
    return bool(words & {"book", "booking", "appointment", "reschedule", "अपॉइंटमेंट", "ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್"})


def nurse_briefing(*, acoustic: bool, appointment: bool, language: str, verified: bool,
                   cue: str | None = None) -> str:
    reasons = {
        "reported_worsening": "The caller said they felt worse after mentioning symptoms.",
        "repeated_help_after_symptom": "The caller asked for help repeatedly after mentioning symptoms.",
        "vocal_fear_with_symptoms": "Sahay flagged a voice cue alongside repeated symptom-related speech.",
        "l2_classifier": "The language safety classifier flagged the caller's wording for review.",
    }
    default = ("Sahay flagged repeated breath-like sounds for nurse review." if acoustic else
               "Sahay requested a handoff for this call.")
    reason = reasons.get(cue, default)
    context = "The caller mentioned an appointment." if appointment else ""
    identity = "" if verified else "Patient identity has not been verified."
    return " ".join(part for part in (
        reason, context, f"The caller is still on the line. Language: {LANGUAGE_NAMES[language]}.", identity,
    ) if part)


async def publish_briefing(url, room_name, staff_identity, text, tts, still_claimed):
    """Use an independent publisher so its deny-by-default ACL covers only this track."""
    publisher = rtc.Room()
    source = None
    subscribed = asyncio.Event()
    token = (api.AccessToken().with_identity("briefing-" + uuid4().hex)
             .with_ttl(timedelta(minutes=1))
             .with_grants(api.VideoGrants(room_join=True, room=room_name, can_publish=True,
                                         can_subscribe=False, can_publish_data=False)).to_jwt())

    @publisher.on("local_track_subscribed")
    def on_subscription(_publication):
        subscribed.set()

    try:
        if not await still_claimed():
            return False
        async with asyncio.timeout(20):
            await publisher.connect(url, token, rtc.RoomOptions(auto_subscribe=False, connect_timeout=5))
            if not await still_claimed():
                return False
            publisher.local_participant.set_track_subscription_permissions(
                allow_all_participants=False,
                participant_permissions=[rtc.ParticipantTrackPermission(
                    participant_identity=staff_identity, allow_all=True,
                )],
            )
            source = rtc.AudioSource(tts.sample_rate, 1, queue_size_ms=200)
            track = rtc.LocalAudioTrack.create_audio_track(BRIEFING_TRACK, source)
            await publisher.local_participant.publish_track(track, rtc.TrackPublishOptions())
            await asyncio.wait_for(subscribed.wait(), timeout=5)
            if not await still_claimed():
                return False
            frames_sent = False
            async with tts.synthesize(text) as stream:
                async for packet in stream:
                    await source.capture_frame(packet.frame)
                    frames_sent = True
            await source.wait_for_playout()
            # Allow for downstream playout buffering before removing the private track.
            await asyncio.sleep(0.4)
            return frames_sent
    finally:
        if source is not None:
            with suppress(Exception):
                await source.aclose()
        await publisher.disconnect()
