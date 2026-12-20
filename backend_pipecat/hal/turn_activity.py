"""Tracks whether a conversation is mid-turn, for the post-reply follow-up window.

After HAL answers, the conversation stays open for a few seconds for a follow-up,
even if the camera has lost the person (they often look away during a long answer).
"""

from __future__ import annotations

import time

# A turn that never reports finishing (e.g. a clip-only reply) stops counting as busy after this.
MAX_BUSY_SECS = 60.0


class TurnActivity:
    def __init__(self) -> None:
        self.busy = False  # user speaking, or HAL thinking/speaking
        self.last_at = time.monotonic()

    def mark(self, *, busy: bool) -> None:
        self.busy = busy
        self.last_at = time.monotonic()

    def remaining(self, window_secs: float) -> float:
        """Seconds before the conversation may close; 0 once it has been quiet long enough."""
        elapsed = time.monotonic() - self.last_at
        if self.busy and elapsed < MAX_BUSY_SECS:
            return window_secs
        return max(0.0, window_secs - elapsed)
