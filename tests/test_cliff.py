from datetime import date

import pytest
from conftest import Repo
from hypothesis import given, settings
from hypothesis import strategies as st

from continuous_release.cliff import CliffError, change_list, next_version
from continuous_release.history import last_release
from continuous_release.versions import Version


def test_old_dated_commit_merged_after_the_tag_is_released(repo):
    repo.commit("feat: a", on=date(2026, 1, 1))
    repo.tag("v2.4.0")
    repo.switch("late")
    repo.commit("fix: early", on=date(2026, 1, 2))
    repo.switch("main")
    repo.commit("fix: b", on=date(2026, 1, 5))
    repo.tag("v2.4.1")
    repo.merge("late")
    assert next_version(repo.path, "main") == Version(2, 4, 2)
    assert "early" in change_list(repo.path, "main", Version(2, 4, 2))


@pytest.mark.parametrize(
    ("start", "message", "body", "want"),
    [
        ("v2.4.1", "feat: x", "", Version(2, 5, 0)),
        ("v2.4.1", "fix(api): x", "", Version(2, 4, 2)),
        ("v2.4.1", "perf: x", "", Version(2, 4, 2)),
        ("v2.4.1", "revert: x", "", Version(2, 4, 2)),
        ("v2.4.1", 'Revert "feat: x"', "This reverts commit 1234567.", Version(2, 4, 2)),
        ("v2.4.1", "build(deps): x", "", Version(2, 4, 2)),
        ("v2.4.1", "feat!: x", "", Version(3, 0, 0)),
        ("v2.4.1", "refactor(api)!: x", "", Version(3, 0, 0)),
        ("v2.4.1", "chore: x", "BREAKING CHANGE: move it", Version(3, 0, 0)),
        ("v0.3.1", "feat!: x", "", Version(0, 4, 0)),
        ("v0.3.1", "feat: x", "", Version(0, 4, 0)),
        ("v0.3.1", "fix: x", "", Version(0, 3, 2)),
        *(
            ("v2.4.1", f"{kind}: x", "", None)
            for kind in ("chore", "ci", "docs", "refactor", "style", "test")
        ),
    ],
)
def test_next_version(repo, start, message, body, want):
    repo.commit("feat: start")
    repo.tag(start)
    repo.commit(message, body=body)
    assert next_version(repo.path, "main") == want


def test_highest_change_decides(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    repo.commit("feat: x")
    repo.commit("fix: y")
    repo.commit("docs: z")
    assert next_version(repo.path, "main") == Version(2, 5, 0)


def test_no_commit_after_the_tag(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    assert next_version(repo.path, "main") is None


def test_hidden_breaking_commit_is_listed(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    repo.commit("chore: drop it", body="BREAKING CHANGE: it is gone")
    assert "**Breaking:** drop it" in change_list(repo.path, "main", Version(3, 0, 0))


def test_change_list_has_ordered_groups_and_no_version_heading(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    fix = repo.commit("fix(api): second")
    feat = repo.commit("feat: first")
    repo.commit('Revert "feat: gone"', body="This reverts commit 1234567.")
    repo.commit("docs: hidden")
    changes = change_list(repo.path, "main", Version(2, 5, 0))
    lines = [line for line in changes.splitlines() if line]
    assert lines[:4] == [
        "### Added",
        f"- first ({feat[:7]})",
        "### Fixed",
        f"- second ({fix[:7]})",
    ]
    assert lines[4] == "### Reverted"
    assert lines[5].startswith("- feat: gone (")
    assert "hidden" not in changes
    assert "start" not in changes


def test_first_release_lists_the_whole_history(repo):
    repo.commit("feat: start")
    repo.commit("fix: more")
    changes = change_list(repo.path, "main", Version(0, 1, 0))
    assert "start" in changes
    assert "more" in changes


def test_tag_of_another_branch_is_ignored(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    repo.switch("release/2.4.x")
    repo.commit("fix: old line")
    repo.tag("v2.4.2")
    repo.switch("main")
    repo.commit("fix: x")
    assert last_release(repo.path, "main") == Version(2, 4, 1)
    assert next_version(repo.path, "main") == Version(2, 4, 2)
    assert "old line" not in change_list(repo.path, "main", Version(2, 5, 0))


def test_the_checkout_does_not_change_the_answer(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    repo.switch("release/2.4.x")
    repo.commit("fix: old line")
    repo.switch("main")
    repo.commit("feat: new")
    assert next_version(repo.path, "release/2.4.x") == Version(2, 4, 2)


def test_lts_mark_on_the_release_commit_is_ignored(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    repo.mark((2, 4), date(2026, 1, 6), "quarter")
    repo.commit("fix: x")
    assert next_version(repo.path, "main") == Version(2, 4, 2)


def test_no_release_tag(repo):
    repo.commit("feat: start")
    assert last_release(repo.path, "main") is None
    assert next_version(repo.path, "main") is None


def test_config_of_the_project_is_ignored(repo):
    (repo.path / "cliff.toml").write_text("[git]\ntag_pattern = 'x'\n")
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    repo.commit("fix: x")
    assert next_version(repo.path, "main") == Version(2, 4, 2)


def test_sha256_repo_names_the_format_and_the_fix(tmp_path):
    repo = Repo(tmp_path / "new", object_format="sha256")
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    repo.commit("fix: x")
    with pytest.raises(CliffError, match=r"sha256.*SHA-1"):
        next_version(repo.path, "main")
    with pytest.raises(CliffError, match=r"sha256.*SHA-1"):
        change_list(repo.path, "main", Version(2, 4, 2))


def revert_subject(subject):
    """The subject that `git revert` writes. A real revert in the tests checks this copy."""
    if subject.startswith('Revert "') and not subject.startswith('Revert "Revert "'):
        return f"Reapply {subject.removeprefix('Revert ')}"
    return f'Revert "{subject}"'


def revert(repo, commit, subject):
    return repo.commit(revert_subject(subject), body=f"This reverts commit {commit}.")


@pytest.mark.parametrize("subject", ["feat: x", "feat!: x", "chore(api)!: x"])
def test_reverted_change_does_not_raise_the_version(repo, subject):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    revert(repo, repo.commit(subject), subject)
    assert next_version(repo.path, "main") == Version(2, 4, 2)
    changes = change_list(repo.path, "main", Version(2, 4, 2))
    assert [line[:2] for line in changes.splitlines() if line] == ["##", "- "]
    assert changes.startswith("### Reverted")


@pytest.mark.parametrize("reverts", range(6))
def test_change_counts_when_its_reverts_are_an_even_number(repo, reverts):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    subject = "feat: x"
    commit = repo.commit(subject)
    for _ in range(reverts):
        commit = revert(repo, commit, subject)
        subject = revert_subject(subject)
    want = Version(2, 5, 0) if reverts % 2 == 0 else Version(2, 4, 2)
    assert next_version(repo.path, "main") == want


def test_revert_of_an_older_release_is_listed(repo):
    old = repo.commit("feat: start")
    repo.tag("v2.4.1")
    revert(repo, old, "feat: start")
    assert next_version(repo.path, "main") == Version(2, 4, 2)


def test_only_a_revert_commit_takes_a_change_back(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    feature = repo.commit("feat: x")
    repo.commit("docs: explain a revert", body=f"This reverts commit {feature}.")
    assert next_version(repo.path, "main") == Version(2, 5, 0)


def test_real_reverts_of_git(repo):
    (repo.path / "a").write_text("1")
    repo.git("add", "a")
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    (repo.path / "a").write_text("2")
    repo.git("add", "a")
    repo.commit("feat: x")
    subject = "feat: x"
    for _ in range(3):
        repo.git("revert", "--no-edit", "HEAD")
        subject = revert_subject(subject)
        assert repo.git("log", "-1", "--format=%s") == subject


def test_change_that_comes_back_is_listed_once(repo):
    repo.commit("feat: start")
    repo.tag("v2.4.1")
    first = revert(repo, repo.commit("feat: x"), "feat: x")
    revert(repo, first, 'Revert "feat: x"')
    lines = change_list(repo.path, "main", Version(2, 5, 0)).splitlines()
    assert [line[:4] for line in lines if line] == ["### ", "- x "]


def test_change_of_an_older_release_that_comes_back_is_released(repo):
    old = repo.commit("feat: x")
    revert(repo, old, "feat: x")
    first = repo.git("rev-parse", "HEAD")
    repo.tag("v2.4.1")
    revert(repo, first, 'Revert "feat: x"')
    assert next_version(repo.path, "main") == Version(2, 5, 0)
    assert "- x (" in change_list(repo.path, "main", Version(2, 5, 0))


def test_released_change_that_goes_and_comes_back_is_no_change(repo):
    old = repo.commit("feat: x")
    repo.tag("v2.4.1")
    revert(repo, revert(repo, old, "feat: x"), 'Revert "feat: x"')
    assert next_version(repo.path, "main") is None


class Change:
    """One change, and the last commit that made it or took it back."""

    def __init__(self, repo, name, start):
        self.repo, self.name, self.start = repo, name, start
        self.subject = f"feat: {name}"
        self.commit = repo.commit(self.subject)
        self.toggles = 0
        if start == "gone":
            self.toggle()
            self.toggles = 0

    def toggle(self):
        self.commit = revert(self.repo, self.commit, self.subject)
        self.subject = revert_subject(self.subject)
        self.toggles += 1

    def wanted(self):
        """The lines of the change list, from the state before and after the span alone."""
        before = self.start == "released"
        after = (self.start != "gone") == (self.toggles % 2 == 0)
        if after and not before:
            return [f"- {self.name}"]
        # A new change that is gone again leaves its revert, so the branch can release a patch.
        is_reverted = not after and self.start != "gone"
        return [f"- feat: {self.name}"] if is_reverted else []


@settings(max_examples=30, deadline=None)
@given(
    st.lists(st.sampled_from(["new", "released", "gone"]), min_size=1, max_size=3),
    st.lists(st.integers(0, 2), max_size=7),
)
def test_change_list_depends_on_the_net_effect_of_the_reverts(tmp_path_factory, starts, toggles):
    repo = Repo(tmp_path_factory.mktemp("reverts"))
    repo.commit("feat: start")
    old = [Change(repo, f"c{at}", start) for at, start in enumerate(starts) if start != "new"]
    repo.tag("v2.4.1")
    new = [Change(repo, f"c{at}", start) for at, start in enumerate(starts) if start == "new"]
    changes = [*old, *new]
    for at in toggles:
        changes[at % len(changes)].toggle()
    wanted = sorted(line for change in changes for line in change.wanted())
    text = change_list(repo.path, "main", Version(9, 0, 0))
    found = sorted(line.rsplit(" (", 1)[0] for line in text.splitlines() if line.startswith("- "))
    assert found == wanted
    is_minor = any(not line.startswith("- feat: ") for line in wanted)
    want = Version(2, 5, 0) if is_minor else Version(2, 4, 2)
    assert next_version(repo.path, "main") == (want if wanted else None)
