import os
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from hypothesis import settings

# Many property tests write files or run a program, and their time follows the load of the
# machine. A time limit for each example fails them at random.
settings.register_profile("no-deadline", deadline=None)
settings.load_profile("no-deadline")


@pytest.fixture(autouse=True)
def plain_git(monkeypatch):
    """Keep the git configuration and the tokens of the person out of each test."""
    for name in list(os.environ):
        if name.startswith("GIT_") or name in {"GH_TOKEN", "GITHUB_TOKEN"}:
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(Path(__file__).with_name("gitconfig")))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")


class Repo:
    """A real git repo that a test builds one commit at a time."""

    def __init__(self, path: Path, object_format: str = "sha1", is_new: bool = True):
        self.path = path
        if not is_new:
            return
        path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main", f"--object-format={object_format}")

    def git(self, *args, on=None):
        env = dict(os.environ)
        if on is not None:
            stamp = datetime(on.year, on.month, on.day, 12, tzinfo=UTC).isoformat()
            env |= {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
        done = subprocess.run(
            ["git", *args], cwd=self.path, env=env, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self, message, *, on: date | None = None, body=""):
        text = f"{message}\n\n{body}" if body else message
        self.git("commit", "-q", "--allow-empty", "-m", text, on=on)
        return self.git("rev-parse", "HEAD")

    def tag(self, name):
        self.git("tag", name)

    def mark(self, line, cut, reason):
        name = f"lts/{line[0]}.{line[1]}"
        self.git("tag", "-a", name, "-m", f"Long-term support\n\nreason: {reason}", on=cut)

    def switch(self, branch, start=None):
        exists = self.git("branch", "--list", branch) != ""
        self.git("switch", "-q", *([] if exists else ["-c"]), branch, *([start] if start else []))

    def merge(self, branch):
        self.git("merge", "-q", "--no-ff", "-m", f"Merge branch '{branch}'", branch)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path / "repo")


@pytest.fixture(scope="session")
def world_template(tmp_path_factory):
    """The first world of a session. Each later one is a copy, because git starts are slow."""
    return tmp_path_factory.mktemp("template")


@pytest.fixture
def world(tmp_path, monkeypatch, world_template):
    from world import World

    return World(tmp_path / "world", monkeypatch, world_template)
