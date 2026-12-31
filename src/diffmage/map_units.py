"""Files to the units the Map draws: functions, methods, and the code between them. Pure.

Units of a file are contiguous and cover every line, so the Map's area is the file's size.
Python is split with `ast`; JavaScript, TypeScript, Go, Rust, C, C++, Java, C#, Ruby and PHP with
tree-sitter (`map_syntax`): real parsers, so the lines are exact. Other files, and files that do not
parse, are one unit each: a guessed function boundary would put a finding on the wrong function,
and a missing split only makes the Map coarser.
"""

from __future__ import annotations

import ast
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

from diffmage import map_syntax
from diffmage.map_syntax import Span

# Files whose size is a maintenance question. Others (docs, data, lock files) take their room on the
# Map but are not checked for size.
CODE_SUFFIXES = frozenset(
    {
        *(".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java"),
        *(".kt", ".kts", ".scala", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".cs"),
        *(".m", ".mm", ".swift", ".rb", ".php", ".pl", ".lua", ".sh", ".bash", ".zsh", ".fish"),
        *(".ex", ".exs", ".erl", ".hs", ".ml", ".clj", ".dart", ".r", ".jl", ".zig", ".nim"),
        *(".vue", ".svelte", ".qml", ".sql", ".ps1"),
    }
)
PYTHON = frozenset({".py", ".pyi"})
PYTHON_COMMENTS = ("#",)


class UnitKind(Enum):
    FUNCTION = "function"  # A top-level function, or a method of a top-level class
    CODE = "code"  # Code between functions: imports, constants, a class's own lines
    FILE = "file"  # A whole file that is not split


@dataclass(frozen=True, slots=True)
class Unit:
    path: str
    name: str  # "Client.send", "send", "module code", or "" for a whole file
    kind: UnitKind
    start: int  # First line, from 1
    end: int  # Last line, included
    head: int = 0  # Where it is opened: a function's first line, past the comments above it
    stop: int = 0  # A function's own last line, before the blank lines after it

    @property
    def opens_at(self) -> int:
        return self.head or self.start

    @property
    def lines(self) -> int:
        return self.end - self.start + 1

    @property
    def size(self) -> int:
        """Lines from the first decorator or `def` to the last line, as linters count: not the
        blank lines and comments above, which are only kept with it for reading."""
        return (self.stop or self.end) - self.opens_at + 1


def is_code(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in CODE_SUFFIXES


def is_split(path: str) -> bool:
    """Whether a file's language is split into functions at all."""
    suffix = PurePosixPath(path).suffix.lower()
    return suffix in PYTHON or suffix in map_syntax.GRAMMARS


def split_file(path: str, lines: Sequence[str]) -> list[Unit]:
    """The units of one file, in line order; none for an empty file."""
    if not lines:
        return []
    whole = [Unit(path, "", UnitKind.FILE, 1, len(lines))]
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in PYTHON:
        found, comments = _python_functions("\n".join(lines)), PYTHON_COMMENTS
    elif grammar := map_syntax.GRAMMARS.get(suffix):
        found, comments = map_syntax.find("\n".join(lines), suffix), grammar.comments
    else:
        return whole
    if not found:
        return whole  # Not that language after all, or nothing to split
    functions, classes = found
    return _fill(path, lines, functions, classes, comments)


def _python_functions(source: str) -> tuple[list[Span], list[Span]] | None:
    """Functions and methods, and the classes holding them, or None when it does not parse."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # Invalid escapes and the like are the code's business
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    functions: list[Span] = []
    classes: list[Span] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            functions.append((_first_line(node), _last_line(node), node.name))
        elif isinstance(node, ast.ClassDef):
            classes.append((_first_line(node), _last_line(node), node.name))
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    name = f"{node.name}.{item.name}"
                    functions.append((_first_line(item), _last_line(item), name))
    if not functions:
        return None
    return functions, classes


def _first_line(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> int:
    return min([node.lineno, *(d.lineno for d in node.decorator_list)])


def _last_line(node: ast.AST) -> int:
    end = getattr(node, "end_lineno", None)
    return end if isinstance(end, int) else getattr(node, "lineno", 1)


def _fill(
    path: str,
    lines: Sequence[str],
    functions: list[Span],
    classes: list[Span],
    comments: tuple[str, ...] = PYTHON_COMMENTS,
) -> list[Unit]:
    """Functions as units, and the lines between them shared out so every line has a unit.

    Blank lines and comments just above a function belong to it: they are usually its heading.
    Other lines between functions are a unit of their own, named after the class they are in.
    Trailing blank lines at the end belong to the last unit.
    """
    units: list[Unit] = []
    line = 1  # The first line not yet in a unit
    for start, end, name in functions:
        start = max(start, line)  # Never overlap, whatever the parser said
        if end < start:
            continue
        heading = start
        while heading > line and _is_quiet(lines[heading - 2], comments):
            heading -= 1
        if heading > line:
            units.append(_code_unit(path, line, heading - 1, lines, classes, comments))
        units.append(Unit(path, name, UnitKind.FUNCTION, heading, end, start, end))
        line = end + 1
    if line <= len(lines):
        if all(_is_quiet(text, comments) for text in lines[line - 1 :]):
            last = units[-1]
            units[-1] = Unit(
                last.path, last.name, last.kind, last.start, len(lines), last.head, last.stop
            )
        else:
            units.append(_code_unit(path, line, len(lines), lines, classes, comments))
    return units


def _code_unit(
    path: str,
    start: int,
    end: int,
    lines: Sequence[str],
    classes: list[Span],
    comments: tuple[str, ...],
) -> Unit:
    code = (n for n in range(start, end + 1) if not _is_quiet(lines[n - 1], comments))
    first_code = next(code, start)
    holding = [(b - a, name) for a, b, name in classes if a <= first_code <= b]
    holder = min(holding)[1] if holding else ""  # The innermost, as classes nest in some languages
    return Unit(path, holder or "module code", UnitKind.CODE, start, end)


def _is_quiet(text: str, comments: tuple[str, ...]) -> bool:
    stripped = text.strip()
    return not stripped or stripped.startswith(comments)
