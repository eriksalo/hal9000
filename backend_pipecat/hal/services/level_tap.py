"""Pass-through taps that report audio loudness to the eye display.

``MicLevelTap`` sits at the input end and sees what the mic hears.
``VoiceLevelTap`` sits *after* ``transport.output()``: the output transport
forwards each chunk downstream only once the (blocking) sound-card write has
returned, so frames arrive there paced at playback speed. Tapping before the
output would see TTS audio in faster-than-realtime bursts instead.

Neither tap alters or drops frames.
"""

from __future__ import annotations

from collections.abc import Callable

from pipecat.frames.frames import Frame, InputAudioRawFrame, OutputAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

LevelSink = Callable[[bytes], None]


class _LevelTap(FrameProcessor):
    frame_type: type[Frame]

    def __init__(self, sink: LevelSink) -> None:
        super().__init__()
        self._sink = sink

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, self.frame_type) and frame.audio:
            self._sink(frame.audio)
        await self.push_frame(frame, direction)


class MicLevelTap(_LevelTap):
    frame_type = InputAudioRawFrame


class VoiceLevelTap(_LevelTap):
    frame_type = OutputAudioRawFrame
