"""A project with a bare origin, a clone of a person, a clone of the runner, and a fake GitHub."""

import shutil
from datetime import date, timedelta

from conftest import Repo
from fake_forge import FakeForge

from continuous_release import remote
from continuous_release.config import Config
from continuous_release.prepare import write_patch
from continuous_release.release import Job, Waits, release_branch
from continuous_release.survey import Request, plan_branch
from continuous_release.versions import Version

TODAY = date(2026, 4, 7)
STEPS = ["mark", "branch", "push", "pr", "merge", "draft", "tag", "publish"]
_PUSHES = {
    "refs/tags/lts/": "mark",
    "refs/heads/release/": "branch",
    "refs/heads/continuous-release/": "push",
    "refs/tags/v": "tag",
}
_CALLS = {
    "open_pr": "pr",
    "merge_pr": "merge",
    "draft_release": "draft",
    "publish_release": "publish",
}


class Stopped(Exception):
    """The runner died after a step."""


class World:
    def __init__(self, path, monkeypatch, template):
        self.monkeypatch = monkeypatch
        # A mark takes its date from git, so git and the plan need the same day.
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"{TODAY.isoformat()}T15:00:00Z")
        is_new = not (template / "run").exists()
        if not is_new:
            shutil.copytree(template, path, dirs_exist_ok=True, symlinks=True)
        self.origin, self.dev, self.run = (
            Repo(path / name, is_new=is_new) for name in ("origin", "dev", "run")
        )
        self.forge = FakeForge(self.origin.path)
        self.config = Config("ci.yml", "publish.yml", ("VERSION",), None, 6, False)
        self.waits = Waits(0, 1, 1, start_minutes=0, merge_minutes=1)
        self.today = TODAY
        if is_new:
            self._build()
            shutil.copytree(path, template, dirs_exist_ok=True, symlinks=True)

    def _build(self):
        self.origin.git("config", "core.bare", "true")
        for clone in (self.dev, self.run):
            # A relative path lets a copy of the whole folder work.
            clone.git("remote", "add", "origin", "../origin")
        self.write("VERSION", "2.4.1\n", "feat: start")
        self.dev.git("push", "-q", "origin", "HEAD:refs/tags/v2.4.1")
        remote.fetch(self.run.path)
        self.run.git("checkout", "-q", "--detach", "origin/main")

    def write(self, name, text, message, branch="main"):
        self._switch(branch)
        (self.dev.path / name).write_text(text)
        self.dev.git("add", "-A")
        return self.commit(message, branch)

    def commit(self, message, branch="main", body=""):
        self._switch(branch)
        head = self.dev.commit(message, body=body)
        self.dev.git("push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return head

    def mark(self, line, cut, reason="quarter"):
        """Create the mark and the LTS branch of a cut that an earlier run made."""
        self.dev.git("fetch", "-q", "--tags", "origin")
        name = f"{line[0]}.{line[1]}"
        self.dev.git("tag", "-a", f"lts/{name}", "-m", f"reason: {reason}", "main", on=cut)
        self.dev.git("push", "-q", "origin", f"refs/tags/lts/{name}")
        self.dev.git("push", "-q", "origin", f"refs/tags/v{name}.1:refs/heads/release/{name}.x")

    def release(self, branch, asked=None, stop_after=None):
        remote.fetch(self.run.path)
        version = None if asked is None else Version.parse(asked)
        plan = plan_branch(self.run.path, self.config, Request(branch, version), self.today)
        with self.monkeypatch.context() as patch:
            if stop_after is not None:
                self._stop_after(patch, stop_after)
            prepared = None
            if self.config.prepare is not None:
                prepared = self.run.path.parent / "prepared"
                shutil.rmtree(prepared, ignore_errors=True)
                write_patch(self.run.path, self.config, plan, prepared)
            job = Job(self.run.path, self.forge, self.config, plan, self.waits, prepared=prepared)
            return release_branch(job)

    def next_quarter(self):
        self.today += timedelta(days=91)

    def head(self, branch):
        return self.origin.git("rev-parse", f"refs/heads/{branch}")

    def refs(self):
        return self.origin.git("for-each-ref", "--format=%(objectname) %(refname)").splitlines()

    def branches(self):
        return self.origin.git("for-each-ref", "--format=%(refname:strip=2)", "refs/heads").split()

    def releases(self):
        tags = self.origin.git("tag", "--list", "v*").split()
        return sorted(Version.parse(tag) for tag in tags)

    def tag_target(self, tag):
        return self.origin.git("rev-parse", f"{tag}^{{commit}}")

    def version_commit(self, branch):
        return self.origin.git("log", "-1", "--format=%H", "--grep=^chore(release)", branch)

    def file(self, ref, name):
        return self.origin.git("show", f"{ref}:{name}")

    def notes(self, version):
        return self.forge.releases[Version.parse(version)].notes

    def _switch(self, branch):
        self.dev.git("fetch", "-q", "origin")
        if branch in self.branches():
            self.dev.git("switch", "-q", "-C", branch, f"origin/{branch}")

    def _stop_after(self, patch, step):
        real_push = remote.push

        def push(repo, source, ref, expected=None):
            real_push(repo, source, ref, expected)
            if step == next(name for start, name in _PUSHES.items() if ref.startswith(start)):
                raise Stopped(step)

        patch.setattr(remote, "push", push)
        for method, name in _CALLS.items():
            if name == step:
                patch.setattr(self.forge, method, _then_stop(getattr(self.forge, method), step))


def _then_stop(real, step):
    def call(*args, **named):
        real(*args, **named)
        raise Stopped(step)

    return call
