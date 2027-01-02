"""The `prepare` script runs in a job with no token, and the release applies its patch."""

import json
from dataclasses import replace

import pytest
from conftest import Repo
from hypothesis import given, settings
from hypothesis import strategies as st
from test_release import merge_by_hand

from continuous_release import prepare, release
from continuous_release.commands import git
from continuous_release.prepare import PrepareError
from continuous_release.survey import Request, plan_branch
from continuous_release.versions import Version

V = Version.parse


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


def test_patch_holds_the_version_commit_and_the_changes_of_the_script(world, tmp_path):
    add_script(world, 'echo "$OLD_VERSION to $NEW_VERSION" >chart.txt')
    write(world, tmp_path / "out")
    patch = (tmp_path / "out" / "prepare.patch").read_text()
    assert "chart.txt" in patch
    assert "2.4.1 to 2.5.0" in patch
    assert "## [2.5.0]" in patch
    assert "b/VERSION" in patch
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
    with pytest.raises(PrepareError, match="changed between"):
        release.propose(job(world, tmp_path / "out"))


def test_patch_for_another_version_is_refused(world, tmp_path):
    add_script(world, "echo a >chart.txt")
    write(world, tmp_path / "out")
    meta = tmp_path / "out" / "prepare.json"
    meta.write_text(json.dumps(json.loads(meta.read_text()) | {"version": "9.0.0"}))
    with pytest.raises(PrepareError, match=r"9\.0\.0"):
        release.propose(job(world, tmp_path / "out"))


def test_file_that_gitignore_names_stays_in_the_version_commit(world, tmp_path):
    (world.dev.path / ".gitignore").write_text("*.gen\n")
    add_script(world, "echo a >chart.gen\ngit add -f chart.gen")
    write(world, tmp_path / "out")
    release.propose(job(world, tmp_path / "out"))
    assert world.file(world.head("continuous-release/main"), "chart.gen") == "a"


def test_script_that_edits_the_changelog_keeps_its_edit(world, tmp_path):
    add_script(world, "echo '<!-- checked -->' >>CHANGELOG.md")
    world.release("main")
    assert "<!-- checked -->" in world.file("v2.5.0", "CHANGELOG.md")


def test_section_of_an_abandoned_version_is_dropped_after_the_patch(world, tmp_path):
    add_script(world, "echo a >chart.txt")
    write(world, tmp_path / "out")
    release.propose(job(world, tmp_path / "out"))
    merge_by_hand(world, "failure")
    world.commit("feat!: y")
    assert world.release("main") == V("3.0.0")
    changelog = world.file("v3.0.0", "CHANGELOG.md")
    assert changelog.count("## [") == 1 and "## [3.0.0]" in changelog


def test_patch_that_cannot_be_read_is_refused(world, tmp_path):
    add_script(world, "true")
    write(world, tmp_path / "out")
    (tmp_path / "out" / "prepare.json").write_text("not json")
    with pytest.raises(PrepareError, match="cannot be read"):
        release.propose(job(world, tmp_path / "out"))


def test_patch_that_does_not_apply_is_refused_with_context(world, tmp_path):
    add_script(world, "true")
    write(world, tmp_path / "out")
    (tmp_path / "out" / "prepare.patch").write_text("not a patch\n")
    with pytest.raises(PrepareError, match="does not apply"):
        release.propose(job(world, tmp_path / "out"))


FILES = st.sampled_from(["a", "dir/b", "dir/c.bin", "new", "deep/er/d"])
EDITS = st.dictionaries(FILES, st.one_of(st.none(), st.binary(max_size=40)), max_size=4)


@settings(max_examples=15)
@given(edits=EDITS)
def test_any_edit_of_the_files_comes_through_the_patch(tmp_path_factory, edits):
    folder = tmp_path_factory.mktemp("round")
    source = Repo(folder / "source")
    for name in ("a", "dir/b", "dir/c.bin"):
        (source.path / name).parent.mkdir(parents=True, exist_ok=True)
        (source.path / name).write_bytes(b"one\r\ntwo")
    source.git("add", "-A")
    source.git("commit", "-q", "-m", "feat: base")
    base = source.git("rev-parse", "HEAD")
    source.git("worktree", "add", "-q", "--detach", str(folder / "target"), base)
    for name, content in edits.items():
        path = source.path / name
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    source.git("add", "-A")
    prepare.save_patch(source.path, base, folder / "patch")
    if (folder / "patch").stat().st_size:
        prepare.load_patch(folder / "target", folder / "patch")
    assert git(folder / "target", "write-tree") == source.git("write-tree")


def test_no_script_and_no_version_write_nothing(world, tmp_path):
    world.commit("feat: x")
    write(world, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    world.release("main")
    world.config = replace(world.config, prepare="prepare.sh")
    write(world, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_abandoned_version_is_released_again_under_the_same_number(world, tmp_path):
    add_script(world, "echo a >chart.txt")
    write(world, tmp_path / "out")
    release.propose(job(world, tmp_path / "out"))
    merge_by_hand(world, "failure")
    world.commit("fix: repair")
    assert world.release("main") == V("2.5.0")
    changelog = world.file("v2.5.0", "CHANGELOG.md")
    assert changelog.count("## [2.5.0]") == 1


def test_repair_that_changes_no_file_gives_an_empty_patch_that_releases(world, tmp_path):
    add_script(world, "true")
    write(world, tmp_path / "out")
    release.propose(job(world, tmp_path / "out"))
    merge_by_hand(world, "failure")
    world.commit("ci: repair")
    write(world, tmp_path / "again")
    assert (tmp_path / "again" / "prepare.patch").stat().st_size == 0
    assert world.release("main") == V("2.5.0")


def test_patch_file_that_is_missing_is_said(world, tmp_path):
    add_script(world, "true")
    write(world, tmp_path / "out")
    (tmp_path / "out" / "prepare.patch").unlink()
    with pytest.raises(PrepareError, match=r"prepare\.patch is missing"):
        release.propose(job(world, tmp_path / "out"))


def test_branch_that_origin_does_not_have_is_refused(world, tmp_path):
    add_script(world, "true")
    plan = replace(plan_of(world), head=None, branch="release/9.9.x")
    with pytest.raises(PrepareError, match="origin has no branch"):
        prepare.write_patch(world.run.path, world.config, plan, tmp_path / "out")
