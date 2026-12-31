from dataclasses import replace
from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st
from rich.cells import cell_len

from diffmage.layout import (
    GUTTER_WIDTH,
    CodeRow,
    Fold,
    GapRow,
    MarkRow,
    NoteRow,
    build_rows,
    note_lines,
    written,
)
from diffmage.model import Block, Explanation, Line, LineKind, Mark, SourceFile
from diffmage.sample import sample_workspace
from diffmage.text import sanitize, split_cells, split_code, truncate, wrap_words

CLIENT = sample_workspace().file("src/http/client.py")


@given(st.text(), st.integers(2, 50))
def test_splitting_loses_nothing_and_fits(text: str, width: int) -> None:
    clean = sanitize(text)
    parts = split_cells(clean, width)
    assert "".join(clean[a:b] for a, b in parts) == clean
    assert all(cell_len(clean[a:b]) <= width for a, b in parts)


@given(st.text(alphabet="ab =&(,ž漢"), st.integers(2, 30))
def test_code_wrapping_loses_nothing_and_fits(text: str, width: int) -> None:
    parts = split_code(text, width)
    assert "".join(text[a:b] for a, b in parts) == text
    assert all(cell_len(text[a:b]) <= width for a, b in parts)
    assert all(a < b for a, b in parts) or text == ""


def test_code_breaks_between_words() -> None:
    text = "from errors import ConnectionFailed, RetriesExhausted"
    assert [text[a:b] for a, b in split_code(text, 45)][1] == "RetriesExhausted"


@given(st.text(), st.integers(2, 50))
def test_prose_fits_and_keeps_every_character(text: str, width: int) -> None:
    clean = sanitize(text)
    lines = wrap_words(clean, width)
    assert all(cell_len(line) <= width for line in lines)
    assert "".join("".join(lines).split()) == "".join(clean.split())


@given(st.text(), st.integers(3, 50))
def test_truncated_text_fits(text: str, width: int) -> None:
    assert cell_len(truncate(sanitize(text), width)) <= width


@given(st.text())
def test_sanitized_text_has_no_control_characters(text: str) -> None:
    assert not any(ord(char) < 32 or 127 <= ord(char) < 160 for char in sanitize(text))


def test_bidi_and_escape_characters_become_visible() -> None:
    assert sanitize("a‮b\x1b[31m") == "a<U+202E>b<U+001B>[31m"


@given(st.integers(20, 160), st.sampled_from(Fold), st.booleans())
def test_every_row_fits_and_code_is_never_lost(width: int, fold: Fold, only: bool) -> None:
    comment = "a comment that is long enough to wrap at some widths\n\n> and a quote"
    marks = [Mark(CLIENT.path, 3, 5, "4-6", comment)]
    rows = build_rows(CLIENT, marks, width, fold, {}, only)
    for row in rows:
        if isinstance(row, (NoteRow, MarkRow)):
            assert cell_len(row.text) <= width - GUTTER_WIDTH
    shown: dict[int, str] = {}
    for row in rows:
        if isinstance(row, CodeRow):
            text = sanitize(CLIENT.lines[row.line].text)
            shown[row.line] = shown.get(row.line, "") + text[row.start : row.end]
    assert all(text == sanitize(CLIENT.lines[i].text) for i, text in shown.items())
    hidden = sum(row.hidden for row in rows if isinstance(row, GapRow))
    assert len(shown) + hidden == len(CLIENT.lines)
    assert all(i in shown for i, line in enumerate(CLIENT.lines) if line.is_change)


def test_a_mark_keeps_its_own_lines() -> None:
    marks = [Mark(CLIENT.path, 3, 3, "4", "First\n\n> quoted\nhttps://example.com/x")]
    rows = [
        r for r in build_rows(CLIENT, marks, 80, Fold.FULL, {}, False) if isinstance(r, MarkRow)
    ]
    assert [r.text.strip() for r in rows] == ["First", "", "> quoted", "https://example.com/x"]
    assert [r.is_first for r in rows] == [True, False, False, False]  # One flag for the mark


def test_one_line_says_when_there_is_more() -> None:
    assert note_lines(Explanation("Short.", why="Because."), 40, Fold.ONE_LINE) == ("Short. …",)
    assert note_lines(Explanation("Short."), 40, Fold.ONE_LINE) == ("Short.",)


def test_an_agents_line_breaks_start_rows() -> None:
    note = Explanation("Deploys again.\nBy hand.", why="Fixed manually.\r\n\nIt worked on staging.")
    rows = ("Deploys again.", "By hand.", "Fixed manually.", "It worked on staging.")
    assert note_lines(note, 60, Fold.FULL) == rows
    assert note_lines(note, 60, Fold.ONE_LINE) == ("Deploys again. By hand. …",)
    assert note_lines(Explanation("a\x1b[31m"), 60, Fold.FULL)[0] == "a<U+001B>[31m"  # Still shown


def test_unknown_reason_is_stated_only_where_one_could_be_given() -> None:
    assert note_lines(Explanation("Short."), 40, Fold.FULL) == ("Short.", "Reason unknown.")
    assert note_lines(Explanation("Short."), 40, Fold.FULL, asks_why=False) == ("Short.",)
    lines = (Line(LineKind.CONTEXT, 1, 1, "a = 1"), Line(LineKind.ADDED, None, 2, "b = 2"))
    blocks = (Block(0, 0, Explanation("Old."), 1), Block(1, 1, Explanation("New."), 2))
    file = SourceFile("a.py", "", lines, blocks)

    def notes(asks_why: bool) -> list[str]:
        rows = build_rows(file, [], 60, Fold.FULL, {}, asks_why=asks_why)
        return [row.text.strip() for row in rows if isinstance(row, NoteRow) and not row.quiet]

    assert notes(True) == ["Old.", "New.", "Reason unknown."]  # Unchanged code has none
    assert notes(False) == ["Old.", "New."]  # As in a pull request


def test_explanations_are_plain_text_at_the_codes_indent() -> None:
    """No comment marker, so the code's own comments stand out."""
    lines = (Line(LineKind.ADDED, None, 1, "    retry()"),)
    for path in ("a.py", "a.rs", "a.json"):
        file = SourceFile(path, "", lines, (Block(0, 0, Explanation("Retries.")),))
        rows = build_rows(file, [], 60, Fold.ONE_LINE, {})
        assert [r.text for r in rows if isinstance(r, NoteRow)] == ["    Retries."]


def test_innermost_block_wins() -> None:
    inner = next(i for i, line in enumerate(CLIENT.lines) if "raise RetriesExhausted" in line.text)
    block = CLIENT.block_at(inner)
    assert block is not None
    assert block.explanation.what.startswith("Reports the last failure")


def test_places_use_real_line_numbers() -> None:
    deleted = next(i for i, line in enumerate(CLIENT.lines) if line.new_number is None)
    assert CLIENT.place(deleted, deleted) == "old 16"
    assert CLIENT.place(deleted, deleted + 1) == "old 16-21"
    assert CLIENT.place(0, 2) == "1-3"


def test_a_full_explanation_has_a_blank_row_above() -> None:
    block = Block(1, 1, Explanation("Does it."), 1)
    file = SourceFile("a.py", "", (Line(LineKind.ADDED, None, 1, "a = 1"),) * 2, (block,))
    rows = build_rows(file, [], 60, Fold.FULL, {})
    assert [type(row).__name__ for row in rows[:3]] == ["CodeRow", "SpaceRow", "NoteRow"]
    folded = build_rows(file, [], 60, Fold.ONE_LINE, {})
    assert not any(type(row).__name__ == "SpaceRow" for row in folded)


def test_the_date_tells_older_explanations_apart() -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC).astimezone()  # Local, as the clock gives it

    def at(**before: float) -> str:
        return (now - timedelta(**before)).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")

    assert written(at(seconds=20), now) == f"Written {now - timedelta(seconds=20):%H:%M} · just now"
    assert written(at(hours=3), now).endswith(" · 3h ago")
    assert written(at(days=4), now) == f"Written {(now - timedelta(days=4)):%-d %b %H:%M} · 4d ago"
    assert written(at(days=400), now) == f"Written {(now - timedelta(days=400)):%-d %b %Y} · 1y ago"
    assert written("", now) == written("nonsense", now) == ""
    note = Explanation("Short.", why="Because.", created="2025-03-02 10:00:00")
    assert note_lines(note, 60, Fold.FULL)[-1] == "Because."  # The date is a row of its own
    lines = (Line(LineKind.ADDED, None, 1, "x = 1"),)
    file = SourceFile("a.txt", "", lines, (Block(0, 0, note),))
    rows = build_rows(file, [], 60, Fold.FULL, {})
    (date,) = [row for row in rows if isinstance(row, NoteRow) and row.quiet]
    assert date.text.startswith("Written 2 Mar 2025 · ") and rows[-2] == date
    one_line = build_rows(file, [], 60, Fold.ONE_LINE, {})
    assert not any(isinstance(row, NoteRow) and row.quiet for row in one_line)


def test_arrows_stop_at_changes_not_at_explained_unchanged_code() -> None:
    lines = tuple(
        Line(LineKind.ADDED if i == 3 else LineKind.CONTEXT, i, i, f"line {i}") for i in range(5)
    )
    old = Block(0, 1, Explanation("Committed earlier, still explained."))
    new = Block(3, 3, Explanation("The change."))
    file = SourceFile("a.py", "", lines, (old, new))
    assert file.units() == [(0, 1), (3, 3)]
    assert file.stops() == [(3, 3)]
    unchanged = SourceFile(
        "a.py", "", tuple(replace(x, kind=LineKind.CONTEXT) for x in lines), (old,)
    )
    assert unchanged.stops() == [(0, 1)]  # Browsing an unchanged file still stops at blocks


def test_a_block_is_reviewed_when_its_changes_are() -> None:
    """Unchanged code a block also covers needs no review, as the commit check agrees."""
    lines = (
        Line(LineKind.CONTEXT, 1, 1, "def f():"),
        Line(LineKind.ADDED, None, 2, "    return 1"),
        Line(LineKind.CONTEXT, 2, 3, "f()"),
    )
    file = SourceFile("a.py", "", lines, (Block(0, 2, Explanation("Calls f.")),))
    assert file.needs_review(0, 2) == frozenset({1})
    assert file.is_reviewed((0, 2), frozenset({1}))  # Its context folded away, never ticked
    assert not file.is_reviewed((0, 2), frozenset({0, 2}))
    unchanged = SourceFile("b.py", "", lines[:1])
    assert unchanged.needs_review(0, 0) == frozenset({0})  # Without changes, all of it
