"""The `prepare` script runs in a job with no token, and the release applies its patch."""

import json
from dataclasses import replace

import pytest

from continuous_release import prepare, release
from continuous_release.prepare import PrepareError
from continuous_release.survey import Request, plan_branch


def add_script(world, body):
    script = world.dev.path / "prepare.sh"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    world.dev.git("add", "-A")
    world.commit("feat: x")
    world.config = replace(world.config, prepare="prepare.sh")


def plan_of(world, branch="main"):
    world.run.git(
        "fetch", "-q", "--prune", "--tags", "origin", "+refs/heads/*:refs/remotes/origin/*"
    )
    return plan_branch(world.run.path, world.config, Request(branch), world.today)


def job(world, prepared):
    plan = plan_of(world)
    return release.Job(
        world.run.path, world.forge, world.config, plan, world.waits, prepared=prepared
    )


def write(world, out):
    prepare.write_patch(world.run.path, world.config, plan_of(world), out)


def test_patch_holds_only_the_changes_of_the_script(world, tmp_path):
    add_script(world, 'echo "$OLD_VERSION to $NEW_VERSION" >chart.txt')
    write(world, tmp_path / "out")
    patch = (tmp_path / "out" / "prepare.patch").read_text()
    assert "chart.txt" in patch
    assert "2.4.1 to 2.5.0" in patch
    assert "CHANGELOG.md" not in patch
    assert "b/VERSION" not in patch
    meta = json.loads((tmp_path / "out" / "prepare.json").read_text())
    assert meta == {"head": world.head("main"), "version": "2.5.0"}


def test_release_applies_the_patch_and_does_not_run_the_script(world, tmp_path):
    runs = tmp_path / "runs"
    add_script(world, f'echo run >>"{runs}"\nprintf "\\000\\001" >blob.bin\nrm VERSION.keep')
    (world.dev.path / "VERSION.keep").write_text("x\n")
    world.dev.git("add", "-A")
    world.commit("fix: a file that the script removes")
    write(world, tmp_path / "out")
    release.propose(job(world, tmp_path / "out"))
    commit = world.head("continuous-release/main")
    names = world.origin.git("ls-tree", "--name-only", commit).split()
    assert "blob.bin" in names
    assert "VERSION.keep" not in names
    assert world.file(commit, "VERSION") == "2.5.0"
    assert "## [2.5.0]" in world.file(commit, "CHANGELOG.md")
    assert runs.read_text() == "run\n"


def test_release_without_a_patch_is_refused(world, tmp_path):
    add_script(world, "true")
    for prepared in (None, tmp_path / "nothing"):
        with pytest.raises(PrepareError, match="cr prepare"):
            release.propose(job(world, prepared))
    assert "continuous-release/main" not in world.branches()


def test_patch_of_an_older_head_is_refused(world, tmp_path):
    add_script(world, "echo a >chart.txt")
    write(world, tmp_path / "out")
    world.commit("fix: a later change")
    with pytest.raises(PrepareError, match="moved"):
        release.propose(job(world, tmp_path / "out"))


def test_patch_for_another_version_is_refused(world, tmp_path):
    add_script(world, "echo a >chart.txt")
    write(world, tmp_path / "out")
    meta = tmp_path / "out" / "prepare.json"
    meta.write_text(json.dumps(json.loads(meta.read_text()) | {"version": "9.0.0"}))
    with pytest.raises(PrepareError, match=r"9\.0\.0"):
        release.propose(job(world, tmp_path / "out"))


def test_script_that_changes_nothing_gives_an_empty_patch(world, tmp_path):
    add_script(world, "true")
    write(world, tmp_path / "out")
    assert (tmp_path / "out" / "prepare.patch").read_bytes() == b""
    release.propose(job(world, tmp_path / "out"))
    assert "continuous-release/main" in world.branches()


def test_no_script_and_no_version_write_nothing(world, tmp_path):
    world.commit("feat: x")
    write(world, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    world.release("main")
    world.config = replace(world.config, prepare="prepare.sh")
    write(world, tmp_path / "out")
    assert not (tmp_path / "out").exists()
