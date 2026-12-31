import pytest
from hypothesis import given
from hypothesis import strategies as st

from continuous_release.cliff import change_list
from continuous_release.messages import TYPES, check_message
from continuous_release.versions import Version

GOOD = [
    "feat: x",
    "fix(api)!: x",
    "fix(api, web): x: y",
    "build(deps): bump a from 1 to 2",
    "Merge pull request #1 from a/b",
    "Merge branch 'a'",
    'Revert "feat: x"',
    'Reapply "feat: x"',
    "chore(release): 2.5.0",
    "feat: x\n\nbody\n\nBREAKING CHANGE: y",
    "feat: x\n",
]


@pytest.mark.parametrize("text", GOOD)
def test_good_message(text):
    assert check_message(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "Add x",
        "feature: x",
        "Feat: x",
        "feat:x",
        "feat: ",
        "feat:  x",
        "feat(): x",
        "feat (api): x",
        "feat(a(b)): x",
        "fixup! feat: x",
        'Reapply "Add x"',
        "",
        "\nfeat: x",
    ],
)
def test_bad_message(text):
    assert "type(scope): subject" in (check_message(text) or "")


def test_body_needs_an_empty_line():
    assert "empty line" in (check_message("feat: x\nbody") or "")


@given(st.text())
def test_any_text_gives_an_answer(text):
    problem = check_message(text)
    assert problem is None or "type(scope): subject" in problem


def test_git_cliff_lists_each_good_message_of_a_releasing_type(repo):
    """The check protects the change list, so both must accept the same text."""
    wanted = {}
    for at, kind in enumerate(["feat", "fix", "perf", "revert", "build"]):
        for form in (
            "{}: s{}",
            "{}(a b/c-d_e.f): s{}",
            "{}!: s{}",
            "{}: s{} (#12): [x] <y>\n\nbody",
        ):
            text = form.format(kind, f"{at}-{len(wanted)}")
            assert check_message(text) is None
            wanted[text.split(": ", 1)[1].split("\n")[0]] = repo.commit(text)
    changes = change_list(repo.path, "main", Version(1, 0, 0))
    assert [subject for subject in wanted if subject not in changes] == []


def test_types_are_the_types_of_the_change_list():
    assert set(TYPES) == {
        *("feat", "fix", "perf", "revert", "build"),
        *("chore", "ci", "docs", "refactor", "style", "test"),
    }


def test_merge_subject_needs_two_parents():
    assert check_message("Merge branch 'a'", is_merge=True) is None
    assert "type(scope): subject" in (check_message("Merge the parsers", is_merge=False) or "")
