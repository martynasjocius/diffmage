"""Making untrusted text safe and measurable in a terminal."""

from __future__ import annotations

import unicodedata

from rich.cells import cell_len, get_character_cell_size

TAB_SIZE = 4


def sanitize(text: str) -> str:
    """Expand tabs, and make control, bidi and other invisible characters visible.

    Source code, chat excerpts and file names can contain terminal escape sequences
    or characters that make code read differently from how it runs.
    """
    if text.isascii() and text.isprintable():
        return text  # By far the most common case.
    out: list[str] = []
    column = 0
    for char in text:
        if char == "\t":
            shown = " " * (TAB_SIZE - column % TAB_SIZE)
        elif unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}:
            shown = f"<U+{ord(char):04X}>"
        else:
            shown = char
        out.append(shown)
        column += cell_len(shown)
    return "".join(out)


def sanitize_lines(text: str) -> list[str]:
    """Each line of prose, made safe. A line break starts a line instead of showing as <U+000A>."""
    return [sanitize(line) for line in text.replace("\r\n", "\n").split("\n")]


def one_line(text: str) -> str:
    """Prose made safe on a single line: its line breaks become spaces."""
    return " ".join(line.strip() for line in sanitize_lines(text) if line.strip())


def split_cells(text: str, width: int) -> list[tuple[int, int]]:
    """Split `text` into (start, end) ranges that each fit in `width` cells."""
    width = max(width, 2)  # A wide character must always fit.
    if text.isascii():
        return [(i, min(i + width, len(text))) for i in range(0, len(text), width)] or [(0, 0)]
    parts: list[tuple[int, int]] = []
    start = used = 0
    for i, char in enumerate(text):
        size = get_character_cell_size(char)
        if used + size > width:
            parts.append((start, i))
            start, used = i, 0
        used += size
    parts.append((start, len(text)))
    return parts


def split_code(text: str, width: int) -> list[tuple[int, int]]:
    """Like `split_cells`, but breaks after a space or punctuation where one is near the edge."""
    parts: list[tuple[int, int]] = []
    start = 0
    while True:
        first = split_cells(text[start:], width)[0]
        end = start + first[1]
        if end >= len(text):
            return [*parts, (start, end)]
        half = start + (end - start) // 2
        soft = next((i for i in range(end, half, -1) if text[i - 1] in " ,;([{=|&+"), end)
        # A break inside an operator such as == or && would mislead.
        if soft < len(text) and text[soft - 1] in "=|&+" and text[soft] in "=|&+":
            soft -= 1
        parts.append((start, soft))
        start = soft


def wrap_words(text: str, width: int) -> list[str]:
    """Wrap prose on spaces, breaking only words that are longer than a line."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if cell_len(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        *full, (start, end) = split_cells(word, width)
        lines.extend(word[a:b] for a, b in full)
        current = word[start:end]
    return [*lines, current] if current else lines


def truncate(text: str, width: int) -> str:
    """Cut `text` to `width` cells, ending with an ellipsis when something was cut."""
    if cell_len(text) <= width:
        return text
    start, end = split_cells(text, max(width - 1, 2))[0]
    return f"{text[start:end].rstrip()}…"
