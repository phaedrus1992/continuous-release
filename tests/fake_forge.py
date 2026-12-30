"""A GitHub that keeps its state in memory, and its branches in a bare git repo."""

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from continuous_release.forge import (
    ReleaseState,
    RunResult,
    VersionPr,
    version_branch,
    version_subject,
)
from continuous_release.versions import Version


@dataclass
class FakeRelease:
    state: ReleaseState
    sha: str
    notes: str


@dataclass
class FakeForge:
    """Implements `Forge`. A test sets `results`, `missing_checks`, `squash`, or `before_merge`."""

    origin: Path
    results: dict[tuple[str, str], RunResult] = field(default_factory=dict)
    missing_checks: int = 0
    squash: bool = False
    before_merge: Callable[[], object] | None = None
    prs: list[tuple[str, VersionPr]] = field(default_factory=list)
    closed: list[tuple[int, str]] = field(default_factory=list)
    bodies: dict[int, str] = field(default_factory=dict)
    releases: dict[Version, FakeRelease] = field(default_factory=dict)
    latest: Version | None = None
    alerts: dict[str, list[str]] = field(default_factory=dict)
    conflicts: set[int] = field(default_factory=set)
    active: list[bool] = field(default_factory=list)
    asked: list[tuple[str, str]] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)
    unknown_conflicts: int = 0

    def run_result(self, workflow: str, sha: str, ref: str) -> RunResult:
        self.asked.append((workflow, sha))
        self.refs.append(ref)
        is_tag = ref.startswith("v")
        if is_tag and self.git("rev-parse", "--verify", "-q", ref, check=False) != sha:
            return "none"
        return self.results.get((workflow, sha), "success")

    def runs_active(self, sha: str) -> bool:
        return self.active.pop(0) if self.active else False

    def version_pr(self, branch: str) -> VersionPr | None:
        ours = [pr for base, pr in self.prs if base == branch]
        is_open = [pr for pr in ours if pr.state == "open"]
        return (is_open or ours or [None])[-1]

    def open_pr(self, branch: str, version: Version, body: str) -> VersionPr:
        assert not [pr for base, pr in self.prs if base == branch and pr.state == "open"]
        head = self.git("rev-parse", "--verify", version_branch(branch))
        subject = self.git("log", "-1", "--format=%s", head)
        assert subject == version_subject(version)
        pr = VersionPr(len(self.bodies) + 1, head, version, "open")
        self.prs.append((branch, pr))
        self.bodies[pr.number] = body
        return pr

    def close_pr(self, pr: VersionPr, reason: str) -> None:
        base = next(base for base, item in self.prs if item == pr)
        self.prs.remove((base, pr))
        self.closed.append((pr.number, reason))
        self.git("update-ref", "-d", f"refs/heads/{version_branch(base)}")

    def has_conflict(self, pr: VersionPr) -> bool | None:
        if self.unknown_conflicts:
            self.unknown_conflicts -= 1
            return None
        return pr.number in self.conflicts

    def merge_pr(self, pr: VersionPr) -> bool:
        if self.before_merge is not None:
            hook, self.before_merge = self.before_merge, None
            hook()
        if self.missing_checks:
            self.missing_checks -= 1
            return False
        base = next(base for base, item in self.prs if item == pr)
        old = self.git("rev-parse", base)
        tree = self.git("merge-tree", "--write-tree", old, pr.head)
        parents = ["-p", old] + ([] if self.squash else ["-p", pr.head])
        text = f"Merge pull request #{pr.number} from a/{version_branch(base)}"
        merged = self.git("commit-tree", tree, *parents, "-m", text)
        self.git("update-ref", f"refs/heads/{base}", merged)
        self.prs[self.prs.index((base, pr))] = (base, replace(pr, state="merged"))
        return True

    def release_state(self, version: Version) -> ReleaseState:
        found = self.releases.get(version)
        return "none" if found is None else found.state

    def draft_release(self, version: Version, sha: str, notes: str) -> None:
        assert version not in self.releases
        self.releases[version] = FakeRelease("draft", sha, notes)

    def publish_release(self, version: Version, latest: bool) -> None:
        assert self.releases[version].state == "draft"
        self.releases[version].state = "published"
        if latest:
            self.latest = version

    def alert_open(self, branch: str) -> bool:
        return branch in self.alerts

    def raise_alert(self, branch: str, text: str) -> None:
        self.alerts.setdefault(branch, []).append(text)

    def clear_alert(self, branch: str) -> None:
        self.alerts.pop(branch, None)

    def git(self, *args: str, check: bool = True) -> str:
        done = subprocess.run(
            ["git", *args],
            cwd=self.origin,
            env=dict(os.environ),
            check=check,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()
