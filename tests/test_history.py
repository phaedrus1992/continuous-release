from datetime import date

import pytest

from continuous_release.commands import CommandError
from continuous_release.history import (
    LtsMark,
    all_releases,
    last_release,
    lts_branches,
    lts_marks,
)
from continuous_release.versions import Version


def test_last_release_is_the_highest_tag_that_the_branch_contains(repo):
    repo.commit("feat: a")
    repo.tag("v2.9.0")
    repo.commit("feat: b")
    repo.tag("v2.10.0")
    repo.switch("release/2.10.x")
    repo.commit("fix: c")
    repo.tag("v2.10.1")
    assert last_release(repo.path, "main") == Version(2, 10, 0)
    assert last_release(repo.path, "release/2.10.x") == Version(2, 10, 1)
    assert all_releases(repo.path) == [Version(2, 9, 0), Version(2, 10, 0), Version(2, 10, 1)]


def test_other_tags_are_not_releases(repo):
    repo.commit("feat: a")
    for name in ("2.4.1", "v2.4", "v2.4.1-rc1", "nightly"):
        repo.tag(name)
    assert last_release(repo.path, "main") is None
    assert all_releases(repo.path) == []


def test_marks_read_cut_date_and_reason(repo):
    repo.commit("feat: a")
    repo.mark((2, 10), date(2026, 4, 7), "major")
    repo.mark((2, 4), date(2026, 1, 6), "quarter")
    assert lts_marks(repo.path) == [
        LtsMark((2, 4), date(2026, 1, 6), "quarter"),
        LtsMark((2, 10), date(2026, 4, 7), "major"),
    ]


def test_mark_date_is_in_utc(repo, monkeypatch):
    repo.commit("feat: a")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-03-31T23:30:00-05:00")
    repo.git("tag", "-a", "lts/2.4", "-m", "reason: quarter")
    assert lts_marks(repo.path)[0].cut == date(2026, 4, 1)


def test_mark_with_no_reason_names_the_tag(repo):
    repo.commit("feat: a")
    repo.git("tag", "-a", "lts/2.4", "-m", "by hand")
    with pytest.raises(ValueError, match=r"lts/2\.4"):
        lts_marks(repo.path)


def test_light_mark_names_the_tag(repo):
    repo.commit("feat: a\n\nreason: quarter")
    repo.tag("lts/2.4")
    with pytest.raises(ValueError, match=r"lts/2\.4"):
        lts_marks(repo.path)


@pytest.mark.parametrize("name", ["lts/2", "lts/02.4", "lts/2.4.x"])
def test_mark_with_a_bad_name_names_the_tag(repo, name):
    repo.commit("feat: a")
    repo.git("tag", "-a", name, "-m", "reason: quarter")
    with pytest.raises(ValueError, match=name):
        lts_marks(repo.path)


def test_lts_branches_come_from_origin_in_numeric_order(repo):
    head = repo.commit("feat: a")
    for name in ("release/2.10.x", "release/2.9.x", "release/4.x", "release/2.4.1", "main"):
        repo.git("update-ref", f"refs/remotes/origin/{name}", head)
    assert lts_branches(repo.path) == ["release/2.9.x", "release/2.10.x"]


def test_git_error_names_the_command_and_its_message(repo):
    with pytest.raises(CommandError, match=r"git tag .*no-such-ref") as error:
        last_release(repo.path, "no-such-ref")
    assert "malformed object name" in str(error.value)
