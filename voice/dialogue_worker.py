"""LiveKit worker dedicated to the fixed synthetic dialogue comparison."""

import asyncio
import json
import logging
from time import perf_counter

from livekit.agents import Agent, AgentServer, AgentSession, JobContext, cli, room_io
from livekit.plugins import silero

from voice.dialogue_demo import AGENT_NAME, BOOKING, PROVIDERS, QUESTION, answer, is_demo_question
from voice.worker import make_recognizer, make_synthesizer

log = logging.getLogger(__name__)
server = AgentServer()


def prewarm(proc):
    proc.userdata["vad"] = silero.VAD.load()


server.setup_fnc = prewarm


@server.rtc_session(agent_name=AGENT_NAME)
async def session_main(ctx: JobContext):
    settings = json.loads(ctx.job.metadata)
    provider = settings["dialogue_demo"]
    if provider not in PROVIDERS.values():
        raise ValueError("Unknown synthetic demo provider")
    await ctx.connect()
    caller = await ctx.wait_for_participant(identity=settings["identity"])
    recognizer, synthesizer = make_recognizer(), make_synthesizer("en")
    synthesizer.prewarm()
    session = AgentSession(stt=recognizer, tts=synthesizer, vad=ctx.proc.userdata["vad"],
                           turn_handling={"turn_detection": "stt", "endpointing": {"min_delay": 0.2}})
    task = None
    booking = settings.get("workflow") == "booking" and provider == "nemotron"
    step = 0

    async def report(status, **details):
        await ctx.room.local_participant.publish_data(
            json.dumps({"status": status, **details}), topic="dialogue-demo", reliable=True,
            destination_identities=[caller.identity],
        )

    async def ready():
        if booking:
            turn = BOOKING[step]
            await report("ready", clip=turn.clip, question=turn.text)
        else:
            await report("ready", clip="dialogue-demo", question=QUESTION)

    async def respond():
        nonlocal step
        started = perf_counter()
        try:
            reply = await asyncio.wait_for(answer(provider, BOOKING[step] if booking else None), timeout=18)
        except Exception as exc:
            code = getattr(getattr(exc, "response", None), "status_code", type(exc).__name__)
            log.warning("Synthetic %s request failed (%s)", provider, code)
            await report("failed", code=code)
            return
        model_ms = round((perf_counter() - started) * 1000)
        handle = session.say(reply.text, add_to_chat_ctx=False, allow_interruptions=False)
        await report("answer", text=reply.text, tool_ms=reply.tool_ms, model_ms=model_ms, backend=reply.backend)
        if booking:
            await handle.wait_for_playout()
            if not handle.interrupted:
                step += 1
                if step == len(BOOKING):
                    await report("complete")
                else:
                    await ready()

    class SyntheticCaller(Agent):
        async def on_user_turn_completed(self, _turn_ctx, new_message):
            nonlocal task
            if (task is None or (booking and task.done() and step < len(BOOKING))) and new_message.text_content:
                question = BOOKING[step].text if booking else QUESTION
                if is_demo_question(new_message.text_content, question):
                    task = asyncio.create_task(respond())
                else:
                    await report("unrecognized")

    async def shutdown():
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(recognizer.aclose(), synthesizer.aclose())

    ctx.add_shutdown_callback(shutdown)
    await session.start(
        agent=SyntheticCaller(instructions="Play the fixed, synthetic demonstration."),
        room=ctx.room, record=False,
        room_options=room_io.RoomOptions(participant_identity=caller.identity, text_output=False,
                                         text_input=False, delete_room_on_close=True),
    )
    await ready()


if __name__ == "__main__":
    cli.run_app(server)
