"""LiveKit transport for the existing streaming receptionist."""
import asyncio
from contextlib import suppress
from time import perf_counter
import json
import logging
import os
from re import fullmatch
import sys

from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, cli, room_io, stt, tts
from livekit.plugins import sarvam, silero

from agent.brain import Agent as Receptionist, Say, ToolUse
from agent.voice_booking import confirms_registration, otp_code, registration_gender
from agent.voice_turn import requested_language, simple_reply, slot_choice
from voice.briefing import appointment_intent, nurse_briefing, publish_briefing
from voice.control import VoiceJourney, confirms_booking
from voice.emotion import EmotionWindow, FEAR_THRESHOLD, VocalEmotion
from voice.mac_tts import MacTTS
from voice.review import VoiceReview
from voice.distress import BreathCue, FRAME_MS, SAMPLE_RATE
from agent.llm import configured_model, credential_issue, default_client, model_provider, ollama_endpoint
from safety import classifier
from safety.conversation import ConversationSafety
from safety.lexicon import declines_recording, injection_attempt, top_flag, wants_human
from knowledge import catalog
from safety import scripts

load_dotenv()
log = logging.getLogger(__name__)
server = AgentServer()

_SHUBH_BILINGUAL = {"model": "bulbul:v4-flash", "speaker": "shubh_enhi_banking"}
_VOICES = {
    "en": {**_SHUBH_BILINGUAL, "target_language_code": "en-IN"},
    "hi-en": {**_SHUBH_BILINGUAL, "target_language_code": "hi-IN"},
    "hi": {**_SHUBH_BILINGUAL, "target_language_code": "hi-IN"},
    "kn": {"model": "bulbul:v3", "speaker": "shubh", "target_language_code": "kn-IN"},
}


def sarvam_keys(explicit: str | None = None) -> tuple[str | None, ...]:
    if explicit is not None:
        return (explicit,)
    primary = os.getenv("SARVAM_API_KEY", "")
    backups = os.getenv("SARVAM_FALLBACK_API_KEYS", "").split(",")
    return tuple(dict.fromkeys(key.strip() for key in (primary, *backups) if key.strip())) or (None,)


class SarvamSpeechFallback(tts.FallbackAdapter):
    def __init__(self, providers: list, local: MacTTS | None):
        self.providers = providers
        self.local = local
        self.local_stream = tts.StreamAdapter(tts=local) if local else None
        super().__init__([*providers, self.local_stream] if self.local_stream else providers, max_retry_per_tts=0)

    def update_options(self, *, model: str, target_language_code: str, speaker: str):
        for provider in self.providers:
            provider.update_options(model=model, target_language_code=target_language_code, speaker=speaker)
        if self.local:
            self.local.language = target_language_code

    async def aclose(self):
        await super().aclose()
        if self.local_stream:
            await self.local_stream.aclose()
        await asyncio.gather(*(provider.aclose() for provider in self.providers))


class SarvamRecognitionFallback(stt.FallbackAdapter):
    def __init__(self, providers: list):
        self.providers = providers
        super().__init__(providers, max_retry_per_stt=0)

    async def aclose(self):
        await super().aclose()
        await asyncio.gather(*(provider.aclose() for provider in self.providers))


def make_synthesizer(language, *, http_session=None, api_key=None):
    options = _VOICES[language]
    providers = [
        sarvam.TTS(**options, api_key=key,
                   speech_sample_rate=24000, output_audio_codec="linear16", min_buffer_size=30,
                   pace=0.98, temperature=0.45, enable_preprocessing=True, http_session=http_session)
        for key in sarvam_keys(api_key)
    ]
    mac_fallback = sys.platform == "darwin" and os.getenv("SAHAY_MAC_TTS_FALLBACK") == "1"
    local = MacTTS(options["target_language_code"]) if mac_fallback else None
    if len(providers) > 1 or local:
        return SarvamSpeechFallback(providers, local)
    return providers[0]


def prewarm(proc):
    proc.userdata["vad"] = silero.VAD.load()
    if path := os.getenv("SAHAY_EMOTION_ONNX"):
        try:
            proc.userdata["emotion"] = VocalEmotion(path)
        except Exception as exc:
            log.warning("Voice emotion model unavailable (%s)", type(exc).__name__)


server.setup_fnc = prewarm


@server.on("worker_started")
def preload_local_dialogue():
    if model_provider() != "ollama" or credential_issue() or ollama_endpoint()[1]:
        return
    model = configured_model("ollama")
    if model.endswith((":cloud", "-cloud")):
        return

    def preload():
        try:
            with default_client(provider="ollama") as client:
                client.preload(model)
            log.info("Local dialogue model warmed")
        except Exception as exc:
            log.warning("Could not warm the local dialogue model: %s", type(exc).__name__)

    asyncio.create_task(asyncio.to_thread(preload))


def make_recognizer(api_key=None, *, http_session=None):
    # The similarly named sarvam.STT uses the legacy final-only endpoint.
    providers = [
        sarvam.STTRealtime(model="saaras:v4", language="auto", stream_type="balanced", mode="codemix",
                           endpointing="vad", return_timestamps=True, api_key=key,
                           http_session=http_session, vad_min_silence_ms=700)
        for key in sarvam_keys(api_key)
    ]
    return SarvamRecognitionFallback(providers) if len(providers) > 1 else providers[0]


@server.rtc_session(agent_name="sahay")
async def session_main(ctx: JobContext):
    if problem := credential_issue():
        raise RuntimeError(problem)
    settings = json.loads(ctx.job.metadata)
    await ctx.connect()
    await ctx.wait_for_participant(identity=settings["identity"])
    journey_url = os.getenv("JOURNEY_URL", "http://127.0.0.1:8170")
    port = VoiceJourney(journey_url, os.getenv("TWIN_URL", "http://127.0.0.1:8171"))
    brain = Receptionist(port, phone=settings.get("phone"), channel="voice",
                         language=settings.get("initial_language", "hi-en"), trace_dir=None, live_voice=True)
    classify_urgency = os.getenv("SAHAY_URGENCY_MODEL") == "1"
    conversation = ConversationSafety()
    try:
        greetings = await asyncio.to_thread(brain.start)
        sid = brain.session_id
        await asyncio.to_thread(port.register_voice, sid, ctx.room.name, settings)
        tts_language = brain.lang
        tts = make_synthesizer(tts_language)
        tts.prewarm()
        recognizer = make_recognizer()
        call = AgentSession(stt=recognizer, tts=tts, vad=ctx.proc.userdata["vad"],
                            turn_handling={"turn_detection": "stt", "endpointing": {"min_delay": 0.2}})
    except BaseException:
        try:
            if brain.session_id:
                await asyncio.to_thread(brain.hangup)
        finally:
            port.close()
        raise
    voice_review = None

    def say(text, **options):
        if voice_review is not None:
            if isinstance(text, str):
                voice_review.event("reply", text=text, language=tts_language)
            else:
                source = text
                review = voice_review

                async def logged():
                    async for chunk in source:
                        review.event("reply", text=chunk.strip(), language=tts_language)
                        yield chunk

                text = logged()
        return call.say(text, **options)

    lock = asyncio.Lock()
    staff = set()
    tasks: set[asyncio.Task] = set()
    input_start: asyncio.Task | None = None
    review_task: asyncio.Task | None = None
    recognition_fault = None
    handoff_timer: asyncio.Task | None = None
    utterance_open = False
    closing = False
    readback = None
    callback_lock = asyncio.Lock()
    callback_saved = False
    breath_task: asyncio.Task | None = None
    breath_track = None
    acoustic_task: asyncio.Task | None = None
    review_cue = None
    emergency_route = None
    vocal_fear_epoch = None
    vocal_fear_at = 0.0
    briefing_task: asyncio.Task | None = None
    caller_language = brain.lang
    mentioned_appointment = False

    def queue(coro):
        task = asyncio.create_task(coro)
        tasks.add(task)

        def done(finished):
            tasks.discard(finished)
            if not finished.cancelled() and finished.exception():
                log.warning("Voice action stopped: %s", type(finished.exception()).__name__)
        task.add_done_callback(done)
        return task

    def begin_input():
        nonlocal input_start, review_task, utterance_open
        if utterance_open:
            return port.current_epoch
        utterance_open = True
        port.current_epoch += 1
        ticket = port.current_epoch
        call.interrupt(force=True)
        input_start = queue(asyncio.to_thread(port.signal, sid, ticket, "start"))
        review_task = None
        return ticket

    if isinstance(recognizer, SarvamRecognitionFallback):
        @recognizer.on("stt_availability_changed")
        def recognition_availability(event):
            nonlocal recognition_fault, review_task
            if event.available or staff or closing or not utterance_open:
                return
            ticket = port.current_epoch
            previous = review_task or input_start
            recognition_fault = ticket

            async def invalidate():
                if previous:
                    await previous
                await asyncio.to_thread(port.signal, sid, ticket, "review")

            review_task = queue(invalidate())

    async def save_staff_callback():
        nonlocal callback_saved
        async with callback_lock:
            if not callback_saved:
                result = await asyncio.to_thread(port.call, sid, "create_callback", {
                    "reason": "Staff audio could not be confirmed for this voice call",
                    "urgency": ("EMERGENCY" if emergency_route else "URGENT" if review_cue
                                else brain.journey.get("urgency", "ROUTINE")),
                }, "system")
                callback_saved = bool(result.get("ok"))
        return callback_saved

    async def handoff_timeout():
        await asyncio.sleep(30)
        if closing:
            return
        state = await asyncio.to_thread(port.voice, sid)
        if state["handoff"] == "connected":
            return
        if state["staff_identity"]:
            await asyncio.to_thread(port.disengage, sid, state["staff_identity"])
        saved = await save_staff_callback()
        if not closing and not staff:
            message = ("Staff audio has not connected. I have saved a request for staff to follow up."
                       if saved else
                       "Staff audio has not connected. Please contact the hospital desk directly.")
            await say(message, add_to_chat_ctx=False)

    def schedule_handoff():
        nonlocal handoff_timer
        if not closing and (handoff_timer is None or handoff_timer.done()):
            handoff_timer = queue(handoff_timeout())

    loop = asyncio.get_running_loop()
    port.on_transfer = lambda: loop.call_soon_threadsafe(schedule_handoff)

    async def request_nurse(request, evidence, cue, language):
        nonlocal review_cue, readback
        if closing or staff or review_cue:
            return
        call.interrupt(force=True)
        result = await asyncio.to_thread(request, sid, evidence)
        if not result["requested"] or emergency_route:
            return
        review_cue = cue
        readback = None
        schedule_handoff()
        if not closing and not staff:
            say(scripts.pick(scripts.NURSE_ON_THE_WAY, language), add_to_chat_ctx=False)

    async def listen_for_breaths(track):
        nonlocal acoustic_task
        detector = BreathCue()
        emotion = ctx.proc.userdata.get("emotion")
        window = EmotionWindow() if emotion else None
        scoring = None

        async def score(samples, epoch):
            nonlocal vocal_fear_epoch, vocal_fear_at
            fear = await asyncio.to_thread(emotion.fear_score, samples)
            if fear >= FEAR_THRESHOLD:
                vocal_fear_epoch, vocal_fear_at = epoch, perf_counter()

        stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1, frame_size_ms=FRAME_MS, capacity=20)
        try:
            async for event in stream:
                if closing or staff or acoustic_task is not None:
                    return
                if evidence := detector.feed(event.frame.data):
                    acoustic_task = queue(request_nurse(port.request_acoustic_nurse, evidence, "audio_distress",
                                                        caller_language))
                    return
                if window and (samples := window.feed(event.frame.data, utterance_open,
                                                       available=scoring is None or scoring.done())) is not None:
                    scoring = queue(score(samples, port.current_epoch))
        finally:
            if scoring and not scoring.done():
                scoring.cancel()
            await stream.aclose()

    @ctx.room.on("track_subscribed")
    def caller_track(track, publication, participant):
        nonlocal breath_task, breath_track
        if (closing or staff or acoustic_task is not None or participant.identity != settings["identity"]
                or track.kind != rtc.TrackKind.KIND_AUDIO or publication.source != rtc.TrackSource.SOURCE_MICROPHONE
                or publication.sid == breath_track):
            return
        if breath_task:
            breath_task.cancel()
        breath_track = publication.sid
        breath_task = queue(listen_for_breaths(track))

    @ctx.room.on("track_unsubscribed")
    def caller_track_removed(_track, publication, participant):
        nonlocal breath_track
        if participant.identity == settings["identity"] and publication.sid == breath_track:
            breath_track = None
            if breath_task:
                breath_task.cancel()

    async def answer(text, ticket, start, review):
        nonlocal readback, tts_language, caller_language, mentioned_appointment, emergency_route, review_cue
        await start
        if review is not None:
            await review
        if closing or staff or ticket != port.current_epoch:
            return
        caller_language = language = brain.reply_language(text)
        mentioned_appointment |= appointment_intent(text)
        if language != tts_language:
            tts.update_options(**_VOICES[language])
            tts_language = language
        ack = await asyncio.to_thread(port.signal, sid, ticket, "complete", confirmed=confirms_booking(text))
        if ack["epoch"] != ticket or ack["phase"] != "ready":
            return
        if emergency_route:
            repeated = scripts.SELF_HARM_REPEAT if emergency_route == "TELE_MANAS_AND_HUMAN" else scripts.EMERGENCY_REPEAT
            say(scripts.pick(repeated, caller_language), add_to_chat_ctx=False)
            return
        flag = top_flag(text[:4000])
        if flag:
            # This path never waits for an interrupted generation to release the dialogue lock.
            result = await asyncio.to_thread(port.request_transcript_safety, sid, text)
            if result["matched"] and result["queued"]:
                review_cue = flag.id
                readback = None
                if flag.tier == "EMERGENCY":
                    emergency_route = flag.route
                    table = scripts.SELF_HARM if flag.route == "TELE_MANAS_AND_HUMAN" else scripts.EMERGENCY
                else:
                    table = scripts.URGENT
                schedule_handoff()
                if not closing and not staff:
                    say(scripts.pick(table, caller_language), add_to_chat_ctx=False)
                return
        if acoustic_task and not acoustic_task.done():
            await asyncio.gather(asyncio.shield(acoustic_task), return_exceptions=True)
        if closing or staff or ticket != port.current_epoch:
            return
        if ticket == recognition_fault:
            line = scripts.pick({
                "en": "I missed part of that. Could you say it again?",
                "hi-en": "आपकी बात का कुछ हिस्सा सुनाई नहीं दिया। फिर से कहेंगे?",
                "hi": "आपकी बात का कुछ हिस्सा सुनाई नहीं दिया। फिर से कहेंगे?",
                "kn": "ನಿಮ್ಮ ಮಾತಿನ ಸ್ವಲ್ಪ ಭಾಗ ಕೇಳಿಸಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಹೇಳಿ.",
            }, caller_language)
            say(line, add_to_chat_ctx=False)
            return
        registration_yes = brain.booking_intake.step == "registration_confirmation" and confirms_registration(text)
        if (not review_cue and not flag and not injection_attempt(text)
                and not wants_human(text) and not declines_recording(text)):
            fear = vocal_fear_epoch in (ticket, ticket - 1) and perf_counter() - vocal_fear_at < 5
            if evidence := conversation.observe(text, vocal_fear=fear):
                await request_nurse(port.request_conversation_nurse, evidence, evidence.reason, caller_language)
                return
            if (classify_urgency and not registration_yes and not confirms_booking(text) and not otp_code(text)
                    and not requested_language(text)
                    and not (brain.booking_intake.step == "gender" and registration_gender(text))
                    and not simple_reply(text, caller_language, brain.journey.get("state", "CONTACT"))
                    and not catalog.PREP.search(text) and not catalog.lookup(text)):
                tier = await asyncio.to_thread(classifier.assess, text, brain.known_names.copy())
                if tier and ticket == port.current_epoch and not review_cue:
                    await request_nurse(port.request_classifier_nurse, tier, "l2_classifier", caller_language)
                    return
        started = perf_counter()
        async with lock:
            if staff or closing or ticket != port.current_epoch:
                return
            offered = None
            registration_readback = None
            events = brain.respond(text, booking_confirmed=ack["confirmed"], nurse_pending=bool(review_cue))
            pending = None
            stop_pulling = False

            async def sentences():
                nonlocal readback, offered, pending, registration_readback
                first_text = True
                first_reply = True
                while not stop_pulling and not staff and not closing and ticket == port.current_epoch:
                    pending = asyncio.create_task(asyncio.to_thread(port.step, ticket, events))
                    event = await asyncio.shield(pending)
                    if event is None or stop_pulling or staff or closing or ticket != port.current_epoch:
                        break
                    if isinstance(event, ToolUse):
                        if event.ok and event.name in ("release_hold", "book_appointment"):
                            readback = None
                        if event.ok and event.name == "hold_slot":
                            readback = (event.data["hold_id"], event.data["read_back"])
                            offered = readback
                        if event.name == "book_appointment" and event.error == "confirmation_required":
                            offered = readback
                        if offered:
                            return
                    if isinstance(event, Say):
                        if first_text or (first_reply and event.kind != "filler"):
                            elapsed = round((perf_counter() - started) * 1000)
                            detail = {"first_text_ms": elapsed} if first_text else {}
                            first_text = False
                            if first_reply and event.kind != "filler":
                                detail["first_reply_ms"] = elapsed
                                first_reply = False
                            queue(asyncio.to_thread(port.record_safety, sid, "voice_timing", detail, "system"))
                        if event.kind == "registration_readback":
                            registration_readback = event.text
                            return
                        if event.kind == "booking_readback" and readback:
                            offered = readback
                            return
                        yield event.text + " "

            async def acknowledge_work():
                await asyncio.sleep(1.4)
                if staff or closing or review_cue or ticket != port.current_epoch:
                    return
                line = scripts.pick({
                    "en": "One moment while I check that.",
                    "hi-en": "एक पल, अभी check करता हूँ।",
                    "hi": "एक पल, अभी देखता हूँ।",
                    "kn": "ಒಂದು ಕ್ಷಣ, ನೋಡುತ್ತೇನೆ.",
                }, language)
                say(line, add_to_chat_ctx=False)

            allowed = brain.allowed
            working = (
                ack["confirmed"] or otp_code(text)
                or registration_yes
                or ("hold_slot" in allowed and slot_choice(text, brain.offered_slots) is not None)
                or "get_slots" in allowed or "release_hold" in allowed
            )
            progress = asyncio.create_task(acknowledge_work()) if working and not review_cue else None
            handle = None
            stream = sentences()
            try:
                # A successful hold yields a readback, not a dialogue sentence.
                # Avoid creating an empty speech handle that can cancel this turn.
                try:
                    first = await anext(stream, None)
                finally:
                    if progress:
                        progress.cancel()
                        with suppress(asyncio.CancelledError):
                            await progress
                if first is not None:
                    async def with_first_sentence():
                        yield first
                        async for sentence in stream:
                            yield sentence

                    handle = say(with_first_sentence(), add_to_chat_ctx=False)
                    await handle.wait_for_playout()
            finally:
                # Let LiveKit stop playback without waiting for a synchronous model step.
                # Keep the turn lock until that step exits, so call history has one writer.
                stop_pulling = True
                try:
                    if pending:
                        await asyncio.shield(pending)
                finally:
                    events.close()
            if (handle is not None and handle.interrupted) or staff or closing or ticket != port.current_epoch:
                return
            if not offered and not registration_readback:
                return
            line = registration_readback or (offered[1] + ". " + confirmations[language])
            sent_frames = 0
            synthesis_complete = False

            async def readback_audio():
                nonlocal sent_frames, synthesis_complete
                async with tts.synthesize(line) as stream:
                    async for audio in stream:
                        if closing or staff or ticket != port.current_epoch:
                            return
                        sent_frames += 1
                        yield audio.frame
                synthesis_complete = sent_frames > 0

            playback = say(line, audio=readback_audio(), add_to_chat_ctx=False)
            await playback.wait_for_playout()
            if synthesis_complete and not playback.interrupted and not staff and not closing and ticket == port.current_epoch:
                if registration_readback:
                    brain.booking_intake.confirmation_played = True
                else:
                    await asyncio.to_thread(port.signal, sid, ticket, "readback", hold_id=offered[0])

    confirmations = {
        "en": "Shall I book that for you? Please say yes to confirm.",
        "hi-en": "इस appointment को confirm करने के लिए हाँ बोलिए।",
        "hi": "इस अपॉइंटमेंट की पुष्टि के लिए हाँ बोलिए।",
        "kn": "ಈ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಖಚಿತಪಡಿಸಲು ಹೌದು ಎಂದು ಹೇಳಿ.",
    }

    class ReceptionistTransport(Agent):
        async def on_user_turn_completed(self, _turn_ctx, new_message):
            nonlocal utterance_open, voice_review
            if staff or closing:
                return
            if new_message.text_content:
                if voice_review is not None and declines_recording(new_message.text_content):
                    voice_review.finish()
                    voice_review = None
                ticket = begin_input()
                queue(answer(new_message.text_content, ticket, input_start, review_task))
            utterance_open = False

    @call.on("user_state_changed")
    def user_state(event):
        if not staff and not closing and event.new_state == "speaking":
            begin_input()

    @call.on("user_input_transcribed")
    def transcribed(event):
        nonlocal review_task
        if staff or closing or event.is_final or not event.transcript.strip():
            return
        ticket = begin_input()
        if review_task is None and top_flag(event.transcript):
            call.interrupt(force=True)
            start = input_start

            async def review():
                await start
                await asyncio.to_thread(port.signal, sid, ticket, "review")

            review_task = queue(review())

    @ctx.room.on("participant_connected")
    def joined(participant):
        if not participant.identity.startswith("staff-"):
            return

        async def check_claim():
            nonlocal briefing_task
            state = await asyncio.to_thread(port.voice, sid)
            if (not closing and state["staff_identity"] == participant.identity
                    and participant.identity in ctx.room.remote_participants and participant.identity not in staff):
                staff.add(participant.identity)
                port.current_epoch += 1
                utterance_reset()
                call.interrupt(force=True)
                briefing_task = queue(brief_staff(participant.identity))

        queue(check_claim())

    async def brief_staff(identity):
        async def still_claimed():
            if closing or identity not in staff or identity not in ctx.room.remote_participants:
                return False
            state = await asyncio.to_thread(port.voice, sid)
            return state["staff_identity"] == identity and state["handoff"] in ("accepted", "connected")

        snapshot = await asyncio.to_thread(port.snapshot, sid)
        verified = snapshot["session"]["level"] in {"MEDIUM", "STRONG"}
        line = nurse_briefing(acoustic=review_cue == "audio_distress", appointment=mentioned_appointment,
                              language=caller_language, verified=verified, cue=brain.handoff_cue or review_cue)
        private_tts = make_synthesizer("en")
        try:
            played = await publish_briefing(os.environ["LIVEKIT_URL"], ctx.room.name, identity, line,
                                            private_tts, still_claimed)
            status = "published" if played else "claim_unavailable"
        except Exception as exc:
            log.warning("Private briefing unavailable: %s", type(exc).__name__)
            status = "unavailable"
        finally:
            await private_tts.aclose()
        await asyncio.to_thread(port.record_safety, sid, "private_briefing", {"status": status}, "system")

    def utterance_reset():
        nonlocal utterance_open
        utterance_open = False

    @ctx.room.on("participant_disconnected")
    def left(participant):
        had_staff = participant.identity in staff
        staff.discard(participant.identity)
        if had_staff and briefing_task:
            briefing_task.cancel()
        if participant.identity.startswith("staff-"):
            queue(asyncio.to_thread(port.disengage, sid, participant.identity))
        if had_staff:
            schedule_handoff()

    @call.on("close")
    def closed(_event):
        nonlocal closing
        closing = True
        ctx.shutdown(reason="call ended")

    async def shutdown():
        nonlocal closing
        closing = True
        if voice_review is not None:
            voice_review.finish()
        if handoff_timer:
            handoff_timer.cancel()
        for task in (breath_task, briefing_task):
            if task:
                task.cancel()
        with suppress(RuntimeError):
            call.interrupt(force=True)
        if tasks:
            await asyncio.gather(*tuple(tasks), return_exceptions=True)
        try:
            handoff = await asyncio.to_thread(port.voice, sid)
            if handoff["handoff"] in ("requested", "accepted", "disconnected") and not brain.ended:
                await save_staff_callback()
        finally:
            try:
                await asyncio.to_thread(brain.hangup)
            finally:
                port.close()

    ctx.add_shutdown_callback(shutdown)
    await call.start(agent=ReceptionistTransport(instructions="Use the Sahay receptionist for all replies."), room=ctx.room,
                     record=False,
                     room_options=room_io.RoomOptions(participant_identity=settings["identity"], text_output=False,
                                                       text_input=False, delete_room_on_close=True))
    if (settings.get("voice_review") is True and call.output.audio is not None
            and fullmatch(r"sahay-[a-f0-9]{32}", ctx.room.name)):
        voice_review = VoiceReview(call.output.audio, ctx.room.name)
        call.output.audio = voice_review
        voice_review.event("started")
    caller = ctx.room.remote_participants.get(settings["identity"])
    if caller:
        for publication in caller.track_publications.values():
            if publication.track is not None:
                caller_track(publication.track, publication, caller)
    if greetings:
        say(greetings[0].text, add_to_chat_ctx=False)


if __name__ == "__main__":
    cli.run_app(server)
