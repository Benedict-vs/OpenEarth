"""Timelapse frame stepping: a date range → the date window of every frame (pure)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

MAX_FRAMES = 400  # request 422s above this before any EE work

StepMode = Literal["interval", "monthly", "quarterly"]


@dataclass(frozen=True)
class FrameWindow:
    """One frame's date window and its burned-in label.

    ``start`` and ``end`` are both **inclusive** (the composite for the frame
    is built over ``[start, end]``); ``label`` is the text drawn onto the frame.
    Earth Engine's ``filterDate`` excludes its end, so every collection query must
    pass :attr:`end_exclusive`, never ``end``.
    """

    index: int
    start: date
    end: date
    label: str

    @property
    def end_exclusive(self) -> date:
        """The day after ``end`` — the end argument for an EE date filter."""
        return self.end + timedelta(days=1)


def _interval_label(start: date, end: date) -> str:
    """Hyphenated range for multi-day windows; the single date when one day.

    ASCII hyphen only: the label is burned in with Pillow's bundled default
    font, which has no en-dash glyph (it rendered as a tofu box).
    """
    if start == end:
        return start.isoformat()
    return f"{start.isoformat()} - {end.isoformat()}"


def _first_of_next_month(d: date) -> date:
    if d.month == 12:
        return date(d.year + 1, 1, 1)
    return date(d.year, d.month + 1, 1)


def frame_windows(
    start: date,
    end: date,
    *,
    mode: StepMode = "interval",
    interval_days: int = 16,
    window_days: int | None = None,
) -> list[FrameWindow]:
    """Step ``[start, end]`` into inclusive frame windows.

    - ``interval``: a window opens every ``interval_days`` from ``start`` and
      spans ``window_days or interval_days`` days (so ``window_days >
      interval_days`` gives rolling overlap); the last window clips to ``end``.
    - ``monthly`` / ``quarterly``: calendar months / quarters intersecting
      ``[start, end]``, clipped at both ends.

    Raises :class:`ValueError` on ``end < start``, non-positive intervals, or a
    frame count over :data:`MAX_FRAMES`.
    """
    if end < start:
        raise ValueError(f"end ({end}) must not be before start ({start}).")

    if mode == "interval":
        windows = _interval_windows(start, end, interval_days, window_days)
    elif mode == "monthly":
        windows = _monthly_windows(start, end)
    elif mode == "quarterly":
        windows = _quarterly_windows(start, end)
    else:  # pragma: no cover - Literal guards this at the type level
        raise ValueError(f"Unknown step mode {mode!r}.")

    if len(windows) > MAX_FRAMES:
        raise ValueError(
            f"{len(windows)} frames exceeds the {MAX_FRAMES}-frame limit; "
            "use a coarser step or a shorter date range."
        )
    return windows


def _interval_windows(
    start: date, end: date, interval_days: int, window_days: int | None
) -> list[FrameWindow]:
    if interval_days <= 0:
        raise ValueError(f"interval_days must be positive; got {interval_days}.")
    span = window_days if window_days is not None else interval_days
    if span <= 0:
        raise ValueError(f"window_days must be positive; got {window_days}.")

    # Count up front so a tiny interval over a long range can't build a huge
    # list before the MAX_FRAMES guard trips.
    n = (end - start).days // interval_days + 1
    if n > MAX_FRAMES:
        raise ValueError(
            f"{n} frames exceeds the {MAX_FRAMES}-frame limit; "
            "use a larger interval or a shorter date range."
        )

    windows: list[FrameWindow] = []
    for i in range(n):
        ws = start + timedelta(days=i * interval_days)
        we = min(ws + timedelta(days=span - 1), end)
        windows.append(FrameWindow(i, ws, we, _interval_label(ws, we)))
    return windows


def _monthly_windows(start: date, end: date) -> list[FrameWindow]:
    windows: list[FrameWindow] = []
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        month_end = _first_of_next_month(cursor) - timedelta(days=1)
        ws = max(cursor, start)
        we = min(month_end, end)
        label = f"{cursor.year:04d}-{cursor.month:02d}"
        windows.append(FrameWindow(len(windows), ws, we, label))
        cursor = _first_of_next_month(cursor)
    return windows


def _quarterly_windows(start: date, end: date) -> list[FrameWindow]:
    windows: list[FrameWindow] = []
    q_start_month = ((start.month - 1) // 3) * 3 + 1
    cursor = date(start.year, q_start_month, 1)
    while cursor <= end:
        quarter = (cursor.month - 1) // 3 + 1
        if quarter == 4:
            next_q = date(cursor.year + 1, 1, 1)
        else:
            next_q = date(cursor.year, cursor.month + 3, 1)
        q_end = next_q - timedelta(days=1)
        ws = max(cursor, start)
        we = min(q_end, end)
        label = f"{cursor.year:04d}-Q{quarter}"
        windows.append(FrameWindow(len(windows), ws, we, label))
        cursor = next_q
    return windows
