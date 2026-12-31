from hypothesis import given
from hypothesis import strategies as st

from diffmage.anchors import Anchor, Found, digest, locate

CODE = ["a", "b", "target 1", "target 2", "c", "d"]


def find(anchor: Anchor, content: list[str]) -> Found | None:
    return locate(anchor, content, digest(content))


def test_moves_with_its_code() -> None:
    anchor = Anchor.make("new", CODE, 2, 3)
    assert find(anchor, ["new", *CODE]) == Found(3, 4)


def test_edited_code_is_outdated_not_lost() -> None:
    anchor = Anchor.make("new", CODE, 2, 3)
    edited = ["a", "b", "target 1", "changed", "more", "c", "d"]
    assert find(anchor, edited) == Found(2, 4, outdated=True)


def test_deleted_code_is_not_found() -> None:
    anchor = Anchor.make("new", CODE, 2, 3)
    assert find(anchor, ["a", "b", "c", "d"]) is None
    assert find(anchor, []) is None


def test_duplicates_are_told_apart_by_context_or_not_at_all() -> None:
    anchor = Anchor.make("new", CODE, 2, 3)
    assert find(anchor, [*CODE, "x", "target 1", "target 2", "y"]) == Found(2, 3)
    assert find(anchor, ["x", "target 1", "target 2", "x", "target 1", "target 2"]) is None
    assert find(anchor, [*CODE, *CODE]) is None


def test_blank_lines_identify_nothing() -> None:
    assert find(Anchor.make("new", ["", "a"], 0, 0), ["b", ""]) is None


def test_survives_json() -> None:
    anchor = Anchor.make("new", CODE, 2, 3)
    assert Anchor.from_json(anchor.to_json()) == anchor


@given(
    st.lists(st.sampled_from("abc "), min_size=1, max_size=12),
    st.lists(st.sampled_from("abc "), max_size=14),
    st.data(),
)
def test_never_claims_a_match_that_is_not_one(
    old: list[str], new: list[str], data: st.DataObject
) -> None:
    start = data.draw(st.integers(0, len(old) - 1))
    end = data.draw(st.integers(start, len(old) - 1))
    found = find(Anchor.make("new", old, start, end), new)
    if found is not None and not found.outdated:
        assert new[found.start : found.end + 1] == old[start : end + 1]
    if found is not None:
        assert 0 <= found.start <= found.end < len(new)
