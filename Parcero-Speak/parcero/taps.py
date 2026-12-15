"""A pass-through pipeline step that reports chosen frames to a callback.

Used to log what the pipeline itself saw (speech-to-text segments, who
started and stopped speaking and when) without changing its behaviour.
"""

from __future__ import annotations

from collections.abc import Callable

from loguru import logger
from pipecat.frames.frames import Frame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


class FrameTap(FrameProcessor):
    def __init__(
        self,
        frame_types: tuple[type[Frame], ...],
        callback: Callable[[Frame], None],
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._frame_types = frame_types
        self._callback = callback

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        # Some frames travel both ways; count each once.
        if direction is FrameDirection.DOWNSTREAM and isinstance(frame, self._frame_types):
            try:
                self._callback(frame)
            except Exception:  # logging must never break the conversation
                logger.exception("FrameTap callback failed")
        await self.push_frame(frame, direction)
