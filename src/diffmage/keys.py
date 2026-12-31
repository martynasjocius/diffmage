"""How a key is shown, the same everywhere: footer, dialogs, help and the Map's action bar.

A key is a keycap: the key on a dark grey block, with a space either side. It needs no colour
of its own, so it never reads as one of the colours that mean something: green, blue, yellow
and red squares, grey for not checked, yellow for the pane with the keys, cyan paths, and the
white block of the selection.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from rich.text import Text

KEY_STYLE = "bold bright_white on bright_black"
ACTION_STYLE = "bright_black"  # What a key does, quiet beside it

Hints = Sequence[tuple[str, str]]


def keycap(key: str) -> Text:
    return Text(f" {key} ", KEY_STYLE)


def hint_text(hints: Hints, action_style: str = ACTION_STYLE) -> Text:
    """ "enter read  space stage", each key a keycap and what it does after it."""
    text = Text()
    for i, (key, action) in enumerate(hints):
        text.append("  " if i else "").append_text(keycap(key)).append(f" {action}", action_style)
    return text


def hint_line(hint: str) -> Text:
    """A dialog's "enter choose   esc cancel": each "key what it does", apart by two spaces or
    more, drawn as the footer draws its keys."""
    pairs = [part.partition(" ") for part in re.split(r" {2,}", hint.strip()) if part]
    return hint_text([(key, action.strip()) for key, _, action in pairs])


def help_keys(help: str, column: int, drawn_at: int) -> Text:
    """The help's lines of keys: the keys before `column` in the text, each a keycap ("gg  G"
    is two), and what they do from `drawn_at`, which leaves room for the caps; any other line
    quiet."""
    text = Text()
    for n, line in enumerate(help.rstrip("\n").split("\n")):
        if n:
            text.append("\n")
        key, action = line[:column], line[column:]
        if not (action and key.endswith("  ") and not action.startswith(" ")):
            text.append(line, ACTION_STYLE)
            continue
        keys = Text(" ").join(keycap(k) for k in re.split(r" {2,}", key.strip()))
        keys.append(" " * max(1, drawn_at - keys.cell_len))
        text.append_text(keys).append(action, ACTION_STYLE)
    return text
