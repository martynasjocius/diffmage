"""The one spinner, for everything that takes a while: the Map's actions and suggested commit
messages alike.

One symbol that pulses: a dot growing to a ring, a bullseye and a disc, and back. Geometric
shapes, so every frame is centred alike; Claude Code's stars, tried first, jumped in size, sat
at different heights, and drew as emoji in some fonts.
"""

from __future__ import annotations

from rich.text import Text

GROWING = "·∘○◎◉●"
FRAMES = GROWING + GROWING[-2:0:-1]
FRAME_SECONDS = 0.25  # Calm, but alive: a whole pulse takes 2.5 s


def frame(seconds: float) -> str:
    """The frame for this long since the wait began, so every spinner of it agrees."""
    return FRAMES[int(seconds / FRAME_SECONDS) % len(FRAMES)]


def row(doing: str, seconds: float) -> Text:
    """A dialog's row while it waits: " ◎ Pushing… 3 s". The space before keeps the spinner off
    the edge: its circles fill their cell."""
    return Text(f" {frame(seconds)} {doing} {seconds:.0f} s")
