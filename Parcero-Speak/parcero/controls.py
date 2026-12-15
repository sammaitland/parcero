"""In-call controls. The data channel carries state, never dialogue."""

from __future__ import annotations

import asyncio

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    LLMContextFrame,
    LLMRunFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from parcero.scenes import SCENES

AUTO_DELAY = 12.0
INSTRUCTIONS = {
    "simplify": "Rephrase what you just said in easier, shorter Spanish, keeping the meaning. No answer or explanation.",
    "word": "Say only ONE useful Spanish word Sam could use for a reply. No full sentence or explanation. Then wait.",
    "example": "Give one possible short Spanish reply from Sam's point of view. Say 'Por ejemplo,' then the reply. "
    "Do not treat this as something Sam said. Wait for his own attempt.",
}
GROUPS = {
    "repeat": "listening",
    "simplify": "listening",
    "word": "language",
    "example": "language",
    "idea": "ideas",
    "auto_idea": "ideas",
    "hold": "time",
    "resume": "time",
    "switch": "scene",
}


class Floor(FrameProcessor):
    """Defer replies while continuing to capture audio and accumulate the learner’s words."""

    def __init__(self, controls):
        super().__init__()
        self.controls = controls
        self.deferred = None

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if direction is FrameDirection.DOWNSTREAM:
            if isinstance(frame, LLMContextFrame):
                if self.controls.held:
                    self.deferred = frame
                    return
                self.deferred = None
                self.controls.busy()
            elif isinstance(
                frame,
                (
                    UserStartedSpeakingFrame,
                    UserStoppedSpeakingFrame,
                    VADUserStartedSpeakingFrame,
                    VADUserStoppedSpeakingFrame,
                ),
            ):
                self.controls.boundary(frame)
        await self.push_frame(frame, direction)

    async def release(self):
        if self.deferred is not None:
            frame, self.deferred = self.deferred, None
            self.controls.busy()
            await self.push_frame(frame)


class Controls:
    def __init__(self, plan, session, context, send):
        self.plan = plan
        self.session = session
        self.context = context
        self.send = send
        self.floor = Floor(self)
        self.last = ""
        self.held = self.voice = self.turn = self.playing = False
        self.pending = True
        self.actions = []
        self.idea_index = 0
        self.timer = None

    def update(self, **extra):
        phase = (
            "mateo"
            if self.playing
            else "speaking"
            if self.voice
            else "held"
            if self.held
            else "listening"
            if self.turn
            else "thinking"
            if self.pending
            else "ready"
        )
        self.send(
            {
                "type": "state",
                "phase": phase,
                "held": self.held,
                "repeatable": bool(self.last),
                **extra,
            }
        )

    def cancel_timer(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def busy(self):
        self.cancel_timer()
        self.pending = True
        self.update()

    def boundary(self, frame):
        self.cancel_timer()
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self.voice = True
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self.voice = False
        elif isinstance(frame, UserStartedSpeakingFrame):
            self.turn = True
            self.pending = False
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self.turn = False
        elif isinstance(frame, BotStartedSpeakingFrame):
            self.playing = True
            self.pending = False
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self.playing = False
            self.pending = False
            if self.plan.auto_idea and self.ready:
                self.timer = asyncio.get_running_loop().call_later(AUTO_DELAY, self.automatic)
        self.update()

    @property
    def ready(self):
        return not (self.voice or self.turn or self.held or self.pending or self.playing)

    def log(self, action, **extra):
        self.session.log_event(
            "support", action=action, group=GROUPS[action], scene=self.plan.scene, **extra
        )
        self.actions.append(action)

    def take_actions(self):
        actions, self.actions = self.actions, []
        return actions

    def automatic(self):
        self.timer = None
        if self.ready:
            self.idea("auto_idea")

    def idea(self, action):
        tasks = SCENES[self.plan.scene].tasks
        i = self.idea_index % len(tasks)
        self.idea_index += 1
        self.log(action, goal=i + 1)
        self.update(idea=tasks[i].idea, goal=i + 1)

    async def handle(self, action, queue):
        if not isinstance(action, str) or action not in GROUPS or action == "auto_idea":
            return
        if action == "resume" and self.held:
            self.held = False
            self.log(action)
            # A current turn will carry the entire accumulated context when it ends.
            if not (self.turn or self.voice):
                await self.floor.release()
            self.update()
            return
        if action == "hold" and not (self.pending or self.playing or self.held):
            self.cancel_timer()
            self.held = True
            self.log(action)
            self.update()
            return
        if action == "idea" and (self.ready or self.held) and not self.voice:
            self.cancel_timer()
            self.idea(action)
            return
        if (
            not self.ready
            or action in ("resume", "hold", "idea")
            or (action == "repeat" and not self.last)
        ):
            self.update(notice="Wait for a gap between turns.")
            return
        self.busy()
        if action == "repeat":
            self.log(action)
            await queue([TTSSpeakFrame(self.last, append_to_context=False)])
            return
        if action == "switch":
            self.plan = self.plan.switch()
            self.idea_index = 0
            self.actions.clear()
            self.last = ""
            self.update(card=self.plan.card())
            instruction = (
                "Leave the old scene. Start this new situation immediately.\n" + self.plan.brief()
            )
        else:
            instruction = INSTRUCTIONS[action]
        self.log(action)
        self.context.add_message(
            {"role": "developer", "content": "Private button request. " + instruction}
        )
        await queue([LLMRunFrame()])
