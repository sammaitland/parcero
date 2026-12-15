"""Parcero: the live conversation loop.

    microphone -> speech-to-text -> Claude -> text-to-speech -> speakers

Run it, open http://localhost:7860 in a browser, press Connect, and talk.
One browser connection is one session. Everything said is recorded to
data/sessions/<timestamp>/ for the coach (coach.py) and for later analysis.

The browser is the microphone and the speakers on purpose: it does echo
cancellation, so the partner does not hear itself through your speakers.

    python bot.py
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys

from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InputAudioRawFrame,
    LLMRunFrame,
    OutputAudioRawFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    AssistantTurnStoppedMessage,
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
    UserTurnStoppedMessage,
)
from pipecat.processors.audio.audio_buffer_processor import AudioBufferProcessor
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.elevenlabs.stt import ElevenLabsRealtimeSTTService
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.turns.user_stop import (
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from parcero.config import (
    PROMPTS_DIR,
    ROOT,
    Settings,
    data_dir,
    load_settings_files,
    missing_keys,
)
from parcero.controls import Controls
from parcero.scenes import Plan, make_brief
from parcero.store import Session
from parcero.taps import FrameTap

load_settings_files()

RECORD_SAMPLE_RATE = 16000  # Hz. Speech does not need more, and it keeps files small.
RECORD_CHUNK_SECONDS = 10  # audio is flushed to disk this often
MIN_TURNS_FOR_COACH = 4  # shorter than this is a mic test, not a session

SPEAKING_EVENTS = {
    VADUserStartedSpeakingFrame: "user_voice_start",  # sound detected
    VADUserStoppedSpeakingFrame: "user_voice_stop",  # silence detected
    UserStartedSpeakingFrame: "user_turn_start",
    UserStoppedSpeakingFrame: "user_turn_stop",  # the turn was judged finished
    BotStartedSpeakingFrame: "partner_start",
    BotStoppedSpeakingFrame: "partner_stop",
}


def load_brief() -> str:
    """The coach's brief for this session, or the first-session diagnostic."""
    brief_path = data_dir() / "brief.md"
    if brief_path.exists() and brief_path.read_text(encoding="utf-8").strip():
        return brief_path.read_text(encoding="utf-8").strip()
    return (PROMPTS_DIR / "first_brief.md").read_text(encoding="utf-8").strip()


def partner_prompt(cfg: Settings, brief: str) -> str:
    template = (PROMPTS_DIR / "partner.md").read_text(encoding="utf-8")
    return template.replace("{name}", cfg.partner_name).replace("{brief}", brief)


def turn_strategies(cfg: Settings) -> UserTurnStrategies:
    """When to decide Sam has finished speaking. This is the difficulty dial.

    timeout: wait PAUSE_ALLOWANCE seconds after the silence detector fires. The
             default, because it is predictable (tests/test_turn_taking.py).
    smart:   an end-of-turn model listens to the audio. If he sounds finished
             the partner replies at once; if he sounds mid-sentence it waits
             through up to PAUSE_ALLOWANCE seconds of silence. Faster, but it
             decides by intonation and can cut a hesitant speaker off.
    """
    if cfg.turn_mode == "timeout":
        stop = SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=cfg.pause_allowance)
    else:
        stop = TurnAnalyzerUserTurnStopStrategy(
            turn_analyzer=LocalSmartTurnAnalyzerV3(
                params=SmartTurnParams(stop_secs=cfg.pause_allowance)
            )
        )
    return UserTurnStrategies(stop=[stop])


def build_services(cfg: Settings, system_prompt: str):
    stt_settings = {"model": cfg.stt_model, "language": Language.ES}
    if cfg.stt_secondary_languages:
        stt_settings["secondary_languages"] = list(cfg.stt_secondary_languages)
    stt = ElevenLabsRealtimeSTTService(
        api_key=os.environ["ELEVENLABS_API_KEY"],
        # Word timings and per-word confidence. Low confidence marks the places
        # where the recogniser may have "repaired" what was actually said.
        include_timestamps=True,
        settings=ElevenLabsRealtimeSTTService.Settings(**stt_settings),
    )

    tts_settings = {"voice": cfg.voice_id, "model": cfg.tts_model, "language": Language.ES}
    if cfg.tts_speed is not None:
        tts_settings["speed"] = cfg.tts_speed
    tts = ElevenLabsTTSService(
        api_key=os.environ["ELEVENLABS_API_KEY"],
        settings=ElevenLabsTTSService.Settings(**tts_settings),
    )

    llm = AnthropicLLMService(
        api_key=os.environ["ANTHROPIC_API_KEY"],
        settings=AnthropicLLMService.Settings(
            model=cfg.live_model,
            system_instruction=system_prompt,
            max_tokens=400,  # turns are meant to be short
            enable_prompt_caching=True,
        ),
    )
    return stt, llm, tts


def start_coach(session: Session) -> None:
    """Review the finished session in the background (see coach.py)."""
    with (session.dir / "coach.log").open("w", encoding="utf-8") as log:
        subprocess.Popen(
            [sys.executable, str(ROOT / "coach.py"), str(session.dir.resolve())],
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=str(ROOT),
            env={**os.environ, "PARCERO_DATA_DIR": str(session.dir.resolve().parent.parent)},
        )
    logger.info(f"Coach started; review will appear in {session.dir}/review.md")


async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
    cfg = Settings.from_env()
    plan = getattr(runner_args, "body", None)
    if isinstance(plan, Plan):
        brief = make_brief(plan, data_dir())
    else:
        plan, brief = Plan(), load_brief()
    session = Session(data_dir(), {**cfg.snapshot(), "plan": plan.model_dump()}, brief)
    logger.info(
        f"Session {session.id}: turn_mode={cfg.turn_mode}, "
        f"pause_allowance={cfg.pause_allowance}s, model={cfg.live_model}"
    )

    stt, llm, tts = build_services(cfg, partner_prompt(cfg, brief))

    context = LLMContext()

    def send(data):
        connection = getattr(runner_args, "webrtc_connection", None)
        if connection:
            connection.send_app_message(data)

    controls = Controls(plan, session, context, send)
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(),
            user_turn_strategies=turn_strategies(cfg),
            # Must outlast the pause allowance, or it would end turns first.
            user_turn_stop_timeout=max(5.0, cfg.pause_allowance + 2.0),
        ),
    )

    # Continuous stereo recording, flushed to disk in chunks: Sam left, partner right.
    recorder = AudioBufferProcessor(
        sample_rate=RECORD_SAMPLE_RATE,
        num_channels=2,
        buffer_size=RECORD_SAMPLE_RATE * 2 * RECORD_CHUNK_SECONDS,
        auto_start_recording=True,
    )

    stt_tap = FrameTap(
        (TranscriptionFrame,),
        lambda frame: session.log_stt(frame.text, frame.result),
    )

    # session.wav begins at the first audio frame the recorder receives, so the
    # session clock starts on that same frame. Every logged `t` then indexes
    # straight into the recording. (A "started speaking" frame arrives a few
    # milliseconds ahead of its audio, so it may start the clock too.)
    def on_speaking_frame(frame):
        session.start_clock()
        detail = {}
        if isinstance(frame, VADUserStartedSpeakingFrame):
            detail["vad_delay_s"] = frame.start_secs
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            detail["vad_delay_s"] = frame.stop_secs
        session.log_event(SPEAKING_EVENTS[type(frame)], **detail)
        if isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
            controls.boundary(frame)

    speaking_tap = FrameTap(tuple(SPEAKING_EVENTS), on_speaking_frame)
    clock_tap = FrameTap(
        (InputAudioRawFrame, OutputAudioRawFrame),
        lambda frame: session.start_clock(),
    )
    latency = UserBotLatencyObserver()

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            stt_tap,
            user_aggregator,
            controls.floor,
            llm,
            tts,
            transport.output(),
            speaking_tap,
            clock_tap,
            recorder,
            assistant_aggregator,
        ]
    )

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[latency],
        enable_rtvi=False,  # No text streams may leave the pipeline.
        idle_timeout_secs=300,
    )
    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    wrap_up_task: asyncio.Task | None = None

    async def wrap_up_later():
        await asyncio.sleep(cfg.session_minutes * 60)
        context.add_message(
            {
                "role": "developer",
                "content": "Time is nearly up. Over your next turn or two, bring the "
                "conversation to a natural close and say goodbye.",
            }
        )
        session.log_event("wrap_up_requested")
        logger.info("Session time reached; the partner will wind down.")

    greeted = False

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        nonlocal wrap_up_task, greeted
        if greeted:
            return
        greeted = True
        send({"type": "connected", "session": session.id})
        context.add_message(
            {
                "role": "developer",
                "content": "Sam has arrived. Follow the brief for the opening line. "
                "One very short greeting and one simple question, then wait.",
            }
        )
        await worker.queue_frames([LLMRunFrame()])
        if cfg.session_minutes > 0 and wrap_up_task is None:
            wrap_up_task = asyncio.create_task(wrap_up_later())

    @transport.event_handler("on_app_message")
    async def on_app_message(transport, message, sender):
        if isinstance(message, dict) and message.get("type") == "help":
            await controls.handle(message.get("action"), worker.queue_frames)

    @worker.event_handler("on_pipeline_error")
    async def on_pipeline_error(worker, frame):
        send({"type": "service-error"})

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Client disconnected")
        await runner.cancel()

    @user_aggregator.event_handler("on_user_turn_stopped")
    async def on_user_turn_stopped(aggregator, strategy, message: UserTurnStoppedMessage):
        session.log_turn(
            "user",
            message.content,
            message.timestamp,
            support=controls.take_actions() if (message.content or "").strip() else None,
            scene=controls.plan.scene,
        )

    @assistant_aggregator.event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(aggregator, message: AssistantTurnStoppedMessage):
        session.log_turn(
            "partner",
            message.content,
            message.timestamp,
            interrupted=message.interrupted,
            scene=controls.plan.scene,
        )
        if (message.content or "").strip() and not message.interrupted:
            controls.last = message.content.strip()
            controls.update()

    @recorder.event_handler("on_audio_data")
    async def on_audio_data(buffer, audio, sample_rate, num_channels):
        session.write_audio(audio, sample_rate, num_channels)

    @latency.event_handler("on_latency_measured")
    async def on_latency_measured(observer, latency_seconds):
        # From Sam's voice stopping to the partner's voice starting. This
        # includes the pause allowance when it was used.
        session.log_event("response_latency", seconds=round(latency_seconds, 3))

    @latency.event_handler("on_latency_breakdown")
    async def on_latency_breakdown(observer, breakdown):
        session.log_event("latency_breakdown", lines=breakdown.turn_contribution_lines())

    try:
        await runner.run()
    finally:
        controls.cancel_timer()
        if wrap_up_task is not None:
            wrap_up_task.cancel()
        try:
            await asyncio.sleep(0.3)  # let the last audio chunk reach the file
        except asyncio.CancelledError:
            pass
        review_expected = cfg.auto_coach and session.nonempty_turns >= MIN_TURNS_FOR_COACH
        session.close(review_expected=review_expected)
        logger.info(f"Session saved to {session.dir}")
        if review_expected:
            start_coach(session)


async def bot(runner_args: RunnerArguments):
    """Entry point the runner calls once per browser connection."""
    transport = await create_transport(
        runner_args,
        {"webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True)},
    )
    await run_bot(transport, runner_args)


if __name__ == "__main__":
    missing = missing_keys(live=True)
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)}. See .env.example.")
    Settings.from_env()  # fail now, not mid-session, if a dial is out of range

    from parcero.web import serve

    logger.remove()
    logger.add(sys.stderr, level="INFO", diagnose=False)
    serve(bot)
