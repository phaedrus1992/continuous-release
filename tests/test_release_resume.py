from datetime import date

import pytest
from world import STEPS, Stopped

from continuous_release.survey import has_unfinished_release
from continuous_release.versions import Version

V = Version.parse


@pytest.mark.parametrize("stop_at", STEPS)
def test_second_run_finishes_and_makes_one_version(world, stop_at):
    world.commit("feat: x")
    with pytest.raises(Stopped):
        world.release("main", stop_after=stop_at)
    world.release("main")
    assert world.releases() == [V("2.4.1"), V("2.5.0")]
    assert world.forge.release_state(V("2.5.0")) == "published"
    assert world.branches() == ["main", "release/2.4.x"]
    assert "lts/2.4" in world.origin.git("tag", "--list")


@pytest.mark.parametrize("stop_at", STEPS)
def test_stopped_run_is_reported_as_unfinished(world, stop_at):
    world.commit("feat: x")
    with pytest.raises(Stopped):
        world.release("main", stop_after=stop_at)
    world.run.git("fetch", "-q", "--prune", "--tags", "origin")
    want = stop_at not in {"mark", "branch", "publish"}
    assert has_unfinished_release(world.run.path, world.forge, "main") is want


def test_old_tag_with_no_release_is_not_unfinished(world):
    world.run.git("fetch", "-q", "--tags", "origin", "+refs/heads/*:refs/remotes/origin/*")
    assert not has_unfinished_release(world.run.path, world.forge, "main")


def test_change_after_a_stop_waits_for_the_next_release(world):
    world.commit("feat: x")
    with pytest.raises(Stopped):
        world.release("main", stop_after="pr")
    world.commit("fix: late")
    assert world.release("main") == V("2.5.0")
    assert "late" not in world.notes("2.5.0")
    assert world.release("main") == V("2.5.1")


def test_cut_after_a_pushed_mark_only_creates_the_branch(world):
    with pytest.raises(Stopped):
        world.release("main", stop_after="mark")
    mark = world.origin.git("rev-parse", "lts/2.4")
    world.release("main")
    assert world.head("release/2.4.x") == world.tag_target("v2.4.1")
    assert world.origin.git("rev-parse", "lts/2.4") == mark


def test_ended_and_deleted_branch_does_not_come_back(world):
    world.mark((2, 4), date(2025, 1, 7))
    world.release("release/2.4.x")
    assert world.branches() == ["main"]
    world.release("main")
    assert world.branches() == ["main"]


@pytest.mark.parametrize("stop_at", STEPS[:-1])
def test_second_try_of_a_manual_run_finishes(world, stop_at):
    with pytest.raises(Stopped):
        world.release("main", asked="3.0.0", stop_after=stop_at)
    assert world.release("main", asked="3.0.0") == V("3.0.0")
    assert world.releases() == [V("2.4.1"), V("3.0.0")]


def test_run_after_a_stopped_merge_with_failed_ci_uses_the_version_again(world):
    world.commit("feat: x")
    with pytest.raises(Stopped):
        world.release("main", stop_after="merge")
    old = world.forge.version_pr("main")
    world.forge.results["ci.yml", old.head] = "failure"
    for step in ("push", "pr", "merge", "draft", "tag"):
        with pytest.raises(Stopped):
            world.release("main", stop_after=step)
    assert world.release("main") == V("2.5.0")
    assert world.releases() == [V("2.4.1"), V("2.5.0")]
    assert world.tag_target("v2.5.0") != old.head
