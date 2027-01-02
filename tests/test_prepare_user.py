"""The `prepare` script runs as a second user, which gets no way to the token."""

import os
import stat

import pytest

from continuous_release.version_files import VersionFileError, run_prepare

# Records each call, and ends the script call with the status in the file `status`.
# The paths are in the text, because `sudo` gets only PATH and HOME.
FAKE_SUDO = """#!/bin/bash
printf '%s\\n' "$*" >>"{folder}/calls"
[[ "$*" == */p.sh && -e "{folder}/status" ]] && exit "$(cat "{folder}/status")"
exit 0
"""


@pytest.fixture
def tree(tmp_path, monkeypatch):
    sudo = tmp_path / "bin" / "sudo"
    sudo.parent.mkdir()
    sudo.write_text(FAKE_SUDO.format(folder=tmp_path))
    sudo.chmod(0o755)
    root = tmp_path / "work" / "tree"
    (root / "sub").mkdir(parents=True)
    for name in ("p.sh", "sub/data", ".git"):
        (root / name).write_text("true\n")
        (root / name).chmod(0o755 if name == "p.sh" else 0o644)
    monkeypatch.setenv("PATH", f"{sudo.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("CR_PREPARE_USER", "crprepare")
    return root


def calls(tree):
    path = tree.parents[1] / "calls"
    return path.read_text().splitlines() if path.exists() else []


def test_script_runs_as_the_other_user_with_a_clean_environment(tree, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    run_prepare(tree, "p.sh", {"NEW_VERSION": "2.5.0"})
    script = calls(tree)[0]
    assert script.startswith(f"-n -u crprepare env -i PATH={os.environ['PATH']} HOME=")
    assert " NEW_VERSION=2.5.0 " in script
    assert f" GIT_CONFIG_VALUE_0={tree} timeout --kill-after=10 600 " in script
    assert script.endswith(f" {tree.resolve() / 'p.sh'}")
    assert "secret" not in script


def test_processes_of_the_other_user_end_and_the_files_come_back(tree):
    run_prepare(tree, "p.sh", {})
    kill, own = calls(tree)[1:]
    assert kill == "-n pkill -KILL -u crprepare"
    assert own.startswith(f"-n chown -R -h {os.getuid()}:{os.getgid()} {tree} ")


def test_processes_of_the_other_user_end_after_a_script_that_fails(tree):
    (tree.parents[1] / "status").write_text("3")
    with pytest.raises(VersionFileError, match="status 3"):
        run_prepare(tree, "p.sh", {})
    assert calls(tree)[1] == "-n pkill -KILL -u crprepare"


@pytest.mark.parametrize("status", ["124", "137"])
def test_script_that_passes_its_time_limit_says_so(tree, status):
    (tree.parents[1] / "status").write_text(status)
    with pytest.raises(VersionFileError, match="did not end in 600 seconds"):
        run_prepare(tree, "p.sh", {})


def test_other_user_can_write_the_files_but_cannot_replace_the_git_file(tree):
    run_prepare(tree, "p.sh", {})
    mode = lambda path: stat.S_IMODE(path.stat().st_mode)
    assert mode(tree) & stat.S_ISVTX
    assert mode(tree / "sub") & 0o007 == 0o007
    assert mode(tree / "sub" / "data") & 0o007 == 0o006
    assert mode(tree / "p.sh") & 0o007 == 0o007
    assert mode(tree / ".git") == 0o644
    assert mode(tree.parent) & 0o001


@pytest.mark.parametrize("user", ["-u", "Root", "a b", "a;b", "a" * 32, "cr\n"])
def test_user_name_that_is_not_a_plain_name_is_refused(tree, monkeypatch, user):
    monkeypatch.setenv("CR_PREPARE_USER", user)
    with pytest.raises(VersionFileError, match="CR_PREPARE_USER"):
        run_prepare(tree, "p.sh", {})
    assert calls(tree) == []
