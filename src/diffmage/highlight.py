"""Syntax highlighting with the terminal's own colours."""

from __future__ import annotations

from functools import cache

from pygments.lexer import Lexer
from pygments.lexers import get_lexer_for_filename  # pyright: ignore[reportUnknownVariableType]
from pygments.token import (
    Comment,
    Keyword,
    Literal,
    Name,
    _TokenType,  # pyright: ignore[reportPrivateUsage]
)
from pygments.util import ClassNotFound
from rich.style import Style

from diffmage.model import LineKind, SourceFile
from diffmage.text import sanitize

Span = tuple[int, Style]  # Length in characters, and how to draw them.

PLAIN = Style()
# Magenta is reserved for explanations, so no code token uses it by default.
_STYLES: tuple[tuple[_TokenType, Style], ...] = (
    (Comment, Style(color="bright_black", italic=True)),
    (Keyword, Style(color="blue")),
    # Softer than the terminal's yellow, which is bright in many themes and outshone the code
    (Literal.String, Style(color="color(179)")),
    (Literal.Number, Style(color="cyan")),
    (Name.Function, Style(color="cyan")),
    (Name.Class, Style(color="cyan", bold=True)),
    (Name.Decorator, Style(color="cyan")),
)


@cache
def _style_for(token: _TokenType) -> Style:
    return next((style for parent, style in _STYLES if token in parent), PLAIN)


def _lexer_for(path: str) -> Lexer:
    try:
        return get_lexer_for_filename(path, stripnl=False, ensurenl=False)
    except ClassNotFound:
        return get_lexer_for_filename("plain.txt", stripnl=False, ensurenl=False)


def highlight(file: SourceFile) -> list[list[Span]]:
    """Spans for every line. The old and new versions are lexed apart, since a mix of
    both is not valid code."""
    result: list[list[Span]] = [[] for _ in file.lines]
    lexer = _lexer_for(file.path)
    for excluded in (LineKind.ADDED, LineKind.DELETED):
        indices = [i for i, line in enumerate(file.lines) if line.kind is not excluded]
        if excluded is LineKind.ADDED and len(indices) == sum(
            line.kind is LineKind.CONTEXT for line in file.lines
        ):
            continue  # Nothing was deleted, so there is no old version worth lexing.
        code = "\n".join(sanitize(file.lines[i].text) for i in indices)
        lines: list[list[Span]] = [[]]
        for token, value in lexer.get_tokens(code):
            style = _style_for(token)
            for n, part in enumerate(value.split("\n")):
                if n:
                    lines.append([])
                if part:
                    lines[-1].append((len(part), style))
        for i, spans in zip(indices, lines, strict=False):
            result[i] = spans
    return result
