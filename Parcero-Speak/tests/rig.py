"""Stand-ins that let the real live loop run with no network, keys or hardware.

    Microphone     the browser's mic: a continuous real-time stream
    ScriptedUser   speech-to-text that "hears" whatever the test says
    VadDrivenSTT   speech-to-text that answers the real voice-activity detector
    FakeLLM        Claude: answers every turn with one fixed line
    FakeTTS        ElevenLabs: answers with half a second of tone per sentence
    FakeTransport  the browser connection, with real-time playback

bot.run_bot itself is not modified; only what it is handed.
"""

from __future__ import annotations

import asyncio
import math
import struct
import wave
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    StartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.utils.time import time_now_iso8601

import bot
from parcero.store import read_jsonl

PARTNER_LINE = "¡Quiubo, parce! ¿Qué más, pues?"
MIC_RATE = 16000
FIXTURES = Path(__file__).parent / "fixtures"


def tone(seconds: float, rate: int = MIC_RATE) -> bytes:
    n = int(seconds * rate)
    return b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 220 * i / rate))) for i in range(n)
    )


def silence(seconds: float, rate: int = MIC_RATE) -> bytes:
    return bytes(int(seconds * rate) * 2)


def speech(name: str) -> bytes:
    """A recorded Spanish phrase (synthetic voice), 16 kHz mono PCM."""
    with wave.open(str(FIXTURES / f"speech_{name}.wav")) as wf:
        assert (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) == (MIC_RATE, 1, 2)
        return wf.readframes(wf.getnframes())


class Microphone(FrameProcessor):
    """A continuous real-time stream: queued audio if there is any, else silence.

    The stream being continuous matters. It is what moves the recording's
    timeline forward through the gaps when nobody is speaking, exactly as a
    browser's microphone does.
    """

    CHUNK_SECONDS = 0.02

    def __init__(self):
        super().__init__()
        self._queue = bytearray()
        self._stream: asyncio.Task | None = None

    def play(self, pcm: bytes) -> None:
        self._queue.extend(pcm)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame) and self._stream is None:
            self._stream = asyncio.create_task(self._run())
        elif isinstance(frame, (CancelFrame, EndFrame)) and self._stream is not None:
            self._stream.cancel()

    async def _run(self):
        loop = asyncio.get_running_loop()
        size = int(self.CHUNK_SECONDS * MIC_RATE) * 2
        due = loop.time()
        while True:
            if len(self._queue) >= size:
                chunk = bytes(self._queue[:size])
                del self._queue[:size]
            else:
                chunk = bytes(size)
            await self.push_frame(
                InputAudioRawFrame(audio=chunk, sample_rate=MIC_RATE, num_channels=1)
            )
            due += self.CHUNK_SECONDS
            await asyncio.sleep(max(0.0, due - loop.time()))


class ScriptedUser(FrameProcessor):
    """Stands where speech-to-text stands and emits what it would emit.

    Announces the turn itself, so it is used with external turn strategies.
    """

    SPEECH_SECONDS = 0.3

    def __init__(self, microphone: Microphone):
        super().__init__()
        self._microphone = microphone

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

    async def say(self, text: str):
        self._microphone.play(tone(self.SPEECH_SECONDS))
        await self.push_frame(UserStartedSpeakingFrame())
        await asyncio.sleep(self.SPEECH_SECONDS)
        words = [
            {"text": w, "start": i * 0.3, "end": i * 0.3 + 0.25, "type": "word", "logprob": -0.1}
            for i, w in enumerate(text.split())
        ]
        await self.push_frame(
            TranscriptionFrame(
                text,
                "sam",
                time_now_iso8601(),
                result={"text": text, "words": words},
                finalized=True,
            )
        )
        await self.push_frame(UserStoppedSpeakingFrame())


class VadDrivenSTT(FrameProcessor):
    """Behaves like the real recogniser in manual-commit mode.

    Each time the real voice-activity detector reports that speech stopped,
    it returns the next scripted segment as a final transcript, a little late.
    """

    LATENCY_SECONDS = 0.15

    def __init__(self, segments: list[str]):
        super().__init__()
        self._segments = list(segments)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, VADUserStoppedSpeakingFrame) and self._segments:
            await asyncio.sleep(self.LATENCY_SECONDS)
            await self.push_frame(
                TranscriptionFrame(
                    self._segments.pop(0), "sam", time_now_iso8601(), result=None, finalized=True
                )
            )


class FakeLLM(FrameProcessor):
    def __init__(self):
        super().__init__()
        self.requests = []

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            self.requests.append(list(frame.context.messages))
            await self.push_frame(LLMFullResponseStartFrame())
            await self.push_frame(LLMTextFrame(PARTNER_LINE))
            await self.push_frame(LLMFullResponseEndFrame())
        else:
            await self.push_frame(frame, direction)


class FakeTTS(TTSService):
    def __init__(self):
        super().__init__(
            push_start_frame=True,
            push_stop_frames=True,
            settings=TTSSettings(model="fake", voice="fake", language=None),
        )

    def can_generate_metrics(self) -> bool:
        return False

    async def run_tts(self, text: str, context_id: str):
        yield TTSAudioRawFrame(
            audio=tone(0.5, 24000), sample_rate=24000, num_channels=1, context_id=context_id
        )


class FakeOutput(BaseOutputTransport):
    async def start(self, frame: StartFrame):
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def write_audio_frame(self, frame) -> bool:
        # A real transport plays audio in real time; so must the stand-in, or
        # the recording's timeline runs ahead of the clock.
        await asyncio.sleep(len(frame.audio) / (frame.sample_rate * 2 * frame.num_channels))
        return True


class FakeTransport(BaseTransport):
    def __init__(self):
        super().__init__()
        self.microphone = Microphone()
        self._output = FakeOutput(TransportParams(audio_out_enabled=True))
        self._register_event_handler("on_client_connected")
        self._register_event_handler("on_app_message")
        self._register_event_handler("on_client_disconnected")

    def input(self):
        return self.microphone

    def output(self):
        return self._output

    async def press(self, action):
        await self._call_event_handler("on_app_message", {"type": "help", "action": action}, "test")

    async def hang_up(self):
        await self._call_event_handler("on_client_disconnected", None)


async def wait_for(predicate, timeout: float = 10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError("condition not reached")
        await asyncio.sleep(0.05)


class LiveSession:
    """Handle on a running offline session."""

    def __init__(self, data: Path, transport: FakeTransport):
        self.data = data
        self.transport = transport
        self.microphone = transport.microphone

    @property
    def dir(self) -> Path | None:
        root = self.data / "sessions"
        found = sorted(root.glob("*")) if root.exists() else []
        return found[0] if found else None

    def turns(self) -> list[dict]:
        return list(read_jsonl(self.dir / "transcript.jsonl")) if self.dir else []

    def events(self) -> list[dict]:
        return list(read_jsonl(self.dir / "events.jsonl")) if self.dir else []

    def count(self, role: str) -> int:
        return sum(1 for t in self.turns() if t["role"] == role)


@asynccontextmanager
async def live_session(tmp_path, monkeypatch, *, stt, turn_strategies=None, env=None):
    """Run bot.run_bot offline. On entry the partner has greeted; on exit the
    session has been hung up and has finished saving."""
    monkeypatch.setenv("PARCERO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTO_COACH", "0")
    monkeypatch.setenv("SESSION_MINUTES", "0")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "fake")
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)

    transport = FakeTransport()
    stt_stage = stt(transport.microphone)
    llm = FakeLLM()
    monkeypatch.setattr(bot, "build_services", lambda cfg, prompt: (stt_stage, llm, FakeTTS()))
    if turn_strategies is not None:
        monkeypatch.setattr(bot, "turn_strategies", turn_strategies)

    session = LiveSession(tmp_path, transport)
    session.stt = stt_stage
    session.llm = llm
    task = asyncio.create_task(bot.run_bot(transport, SimpleNamespace(handle_sigint=False)))
    try:
        await wait_for(lambda: session.dir is not None)
        await asyncio.sleep(0.5)
        # The browser client announces it is ready; the partner greets first.
        await transport._call_event_handler("on_client_connected", None)
        await wait_for(lambda: session.count("partner") >= 1)
        yield session
    finally:
        await transport.hang_up()
        await asyncio.wait_for(task, timeout=10)
