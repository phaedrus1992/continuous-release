import base64

import pytest

from continuous_release import commands, remote
from continuous_release.commands import CommandError, git


def test_token_replaces_a_header_that_a_checkout_stored(repo, monkeypatch):
    key = "http.https://github.com/.extraheader"
    repo.git("config", key, "AUTHORIZATION: basic old")
    monkeypatch.setenv("GH_TOKEN", "secret")
    values = git(repo.path, "config", "--get-all", key, env=remote.git_env()).split("\n")
    # git starts the list again after an empty value.
    login = base64.b64encode(b"x-access-token:secret").decode()
    assert values[values.index("") + 1 :] == [f"AUTHORIZATION: basic {login}"]


def test_no_token_leaves_the_stored_header(repo):
    assert "extraheader" not in " ".join(remote.git_env().values())


def test_missing_ref_is_none(repo):
    head = repo.commit("feat: a")
    assert remote.commit_of(repo.path, "refs/tags/v1.0.0") is None
    assert remote.commit_of(repo.path, "main") == head


def test_failure_of_git_is_not_a_missing_ref(repo, monkeypatch):
    repo.commit("feat: a")
    (repo.path / ".git" / "HEAD").write_text("broken")
    with pytest.raises(CommandError, match="rev-parse"):
        remote.commit_of(repo.path, "main")
    monkeypatch.setattr(commands, "TIMEOUT_SECONDS", 0)
    with pytest.raises(CommandError, match="did not end"):
        remote.commit_of(repo.path, "main")
    with pytest.raises(CommandError, match="did not end"):
        remote.contains(repo.path, "main", "main")


def test_contains(repo):
    first = repo.commit("feat: a")
    second = repo.commit("feat: b")
    assert remote.contains(repo.path, second, first)
    assert not remote.contains(repo.path, first, second)


def test_push_with_no_source_is_refused(repo):
    with pytest.raises(ValueError, match="delete_branch"):
        remote.push(repo.path, "", "refs/heads/main")


@pytest.mark.parametrize("moved", [True, False])
def test_delete_branch_keeps_a_push_that_it_did_not_see(world, moved):
    world.commit("feat: x", "topic")
    remote.fetch(world.run.path)
    if moved:
        world.commit("feat: y", "topic")
        with pytest.raises(CommandError):
            remote.delete_branch(world.run.path, "topic")
    else:
        remote.delete_branch(world.run.path, "topic")
    assert ("topic" in world.branches()) is moved


def test_delete_of_a_branch_that_github_deleted_first(world):
    world.commit("feat: x", "topic")
    remote.fetch(world.run.path)
    world.origin.git("update-ref", "-d", "refs/heads/topic")
    remote.delete_branch(world.run.path, "topic")
