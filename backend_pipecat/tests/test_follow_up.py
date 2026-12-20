"""Follow-up window: a departure must not close the conversation mid-answer."""

import time

from hal.turn_activity import TurnActivity


def test_busy_holds_full_window() -> None:
    activity = TurnActivity()
    activity.mark(busy=True)
    assert activity.remaining(8.0) == 8.0


def test_window_counts_down_after_reply(monkeypatch) -> None:
    activity = TurnActivity()
    activity.mark(busy=False)
    start = activity.last_at
    monkeypatch.setattr(time, "monotonic", lambda: start + 3.0)
    assert activity.remaining(8.0) == 5.0
    monkeypatch.setattr(time, "monotonic", lambda: start + 20.0)
    assert activity.remaining(8.0) == 0.0


def test_stuck_busy_expires(monkeypatch) -> None:
    activity = TurnActivity()
    activity.mark(busy=True)
    start = activity.last_at
    monkeypatch.setattr(time, "monotonic", lambda: start + 120.0)
    assert activity.remaining(8.0) == 0.0
