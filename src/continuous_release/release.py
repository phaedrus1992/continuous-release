"""Drives one branch from its plan to a published release.

Each step reads the state before it writes, so a second run continues a run that stopped.
An app token can expire before a CI run ends, so the phases `propose`, `land`, and `publish` never
wait for a workflow run. The two wait functions only read, and need no app token.
"""

import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from continuous_release import remote
from continuous_release.changelog import extract, insert
from continuous_release.cliff import change_list, next_version
from continuous_release.commands import CommandError, git, run
from continuous_release.config import Config
from continuous_release.forge import (
    Forge,
    VersionPr,
    subject_version,
    version_branch,
    version_subject,
)
from continuous_release.history import all_releases, last_release
from continuous_release.plan import BranchPlan, Cut
from continuous_release.version_files import run_prepare, set_version
from continuous_release.versions import Version

CHANGELOG = "CHANGELOG.md"


class ReleaseError(Exception):
    """A release cannot continue."""


@dataclass(frozen=True)
class Waits:
    """The limits of the waits. `start_minutes` is the time that a new run gets to appear."""

    poll_seconds: float
    ci_minutes: int
    publish_minutes: int
    start_minutes: int = 10
    merge_minutes: int = 5


@dataclass(frozen=True)
class Job:
    """One branch and its plan. The plan comes from the refs of the last fetch."""

    repo: Path
    forge: Forge
    config: Config
    plan: BranchPlan
    waits: Waits

    @property
    def branch(self) -> str:
        return self.plan.branch


def release_branch(
    repo: Path, forge: Forge, config: Config, plan: BranchPlan, waits: Waits
) -> Version | None:
    """Run every phase for one branch. Returns the released version, if any."""
    job = Job(repo, forge, config, plan, waits)
    wait_for_ci(job)
    propose(job)
    wait_for_ci(job)
    land(job)
    wait_for_publish(job)
    return publish(job)


def propose(job: Job) -> None:
    """Cut the LTS branch that is due, and open the version PR."""
    plan = job.plan
    pr = _unfinished_pr(job)
    # A second try of the same manual run asks for the version that the first try tagged.
    if plan.refused and plan.asked and (pr is None or pr.version != plan.asked):
        raise ReleaseError(plan.refused)
    if pr is not None and pr.state == "open":
        pr = _keep_or_close(job, pr)
    if pr is not None:
        return
    if plan.refused:
        raise ReleaseError(plan.refused)
    head = _head(job)
    if plan.version is not None:
        _check_run(job, job.config.ci_workflow, head, f"the head of {job.branch}")
    if plan.cut is not None:
        _cut(job.repo, plan.cut)
    if plan.version is not None:
        _open_version_pr(job, head, plan.version)


def land(job: Job) -> None:
    """Merge the version PR, make the draft release, and push the tag."""
    pr = _unfinished_pr(job)
    if pr is None:
        return
    if pr.state == "open":
        _merge(job, pr)
        remote.fetch(job.repo)
    if not _contains(job.repo, _head(job), pr.head):
        raise ReleaseError(
            f"Cannot tag {pr.version}: {job.branch} does not contain the version commit "
            f"{pr.head} of the pull request #{pr.number}. Allow only a merge commit for a pull "
            "request in the repo settings, then merge the version commit into the branch"
        )
    remote.delete_branch(job.repo, version_branch(job.branch))
    if job.forge.release_state(pr.version) == "none":
        text = git(job.repo, "show", f"{pr.head}:{CHANGELOG}")
        job.forge.draft_release(pr.version, pr.head, extract(text, pr.version))
    tagged = remote.commit_of(job.repo, f"refs/tags/{pr.version.tag}")
    if tagged is None:
        remote.push(job.repo, pr.head, f"refs/tags/{pr.version.tag}")
        remote.fetch(job.repo)
    elif tagged != pr.head:
        raise ReleaseError(
            f"Cannot release {pr.version}: the tag {pr.version.tag} is on {tagged}, not on the "
            f"version commit {pr.head}. Delete the tag, then run the workflow again"
        )


def publish(job: Job) -> Version | None:
    """Publish the draft release, and delete an LTS branch whose support is over."""
    pr = _unfinished_pr(job)
    if pr is not None:
        if pr.state == "open":
            raise ReleaseError(
                f"Cannot publish {pr.version}: the pull request #{pr.number} is not merged. "
                "Run the workflow again"
            )
        tag = pr.version.tag
        if job.config.publish_workflow is not None:
            _check_run(job, job.config.publish_workflow, pr.head, f"the tag {tag}", ref=tag)
        # An older line can release after a newer one, so the tags decide at this moment.
        job.forge.publish_release(pr.version, latest=pr.version == max(all_releases(job.repo)))
    if job.plan.ends and not job.plan.refused:
        _end(job)
    return None if pr is None else pr.version


def wait_for_ci(job: Job) -> None:
    """Wait until CI on the version PR ends, or on the branch head when no version PR is open."""
    workflow = job.config.ci_workflow
    proposed = remote.branch_commit(job.repo, version_branch(job.branch))
    head = proposed or _head(job)
    is_running = _running(job, workflow, head)

    def is_busy() -> bool:
        # A required check can come from another workflow. On the branch head, this run is one.
        return is_running() or (proposed is not None and job.forge.runs_active(head))

    ended = _poll(job.waits, job.waits.ci_minutes, is_busy)
    if not ended and job.forge.run_result(workflow, head) == "running":
        raise ReleaseError(
            f"{workflow} did not end on {head} of {job.branch} in {job.waits.ci_minutes} minutes. "
            "Look at that run, then run the workflow again"
        )


def wait_for_publish(job: Job) -> None:
    """Wait until the publish workflow of a tag that `land` pushed ends."""
    workflow = job.config.publish_workflow
    version = last_release(job.repo, _head(job))
    if workflow is None or version is None:
        return
    head = remote.commit_of(job.repo, f"refs/tags/{version.tag}") or ""
    if subject_version(git(job.repo, "log", "-1", "--format=%s", head)) != version:
        return
    if job.forge.release_state(version) == "published":
        return
    if not _poll(
        job.waits, job.waits.publish_minutes, _running(job, workflow, head, ref=version.tag)
    ):
        raise ReleaseError(
            f"{workflow} did not end on the tag {version.tag} in {job.waits.publish_minutes} "
            "minutes. Look at that run, then run the workflow again"
        )


def _poll(waits: Waits, minutes: int, is_busy: Callable[[], bool]) -> bool:
    """Ask until `is_busy` is false. Returns `False` when the time is over."""
    end = time.monotonic() + minutes * 60
    while is_busy():
        if time.monotonic() >= end:
            return False
        time.sleep(waits.poll_seconds)
    return True


def _running(job: Job, workflow: str, sha: str, ref: str | None = None) -> Callable[[], bool]:
    start_end = time.monotonic() + job.waits.start_minutes * 60

    def is_running() -> bool:
        result = job.forge.run_result(workflow, sha, ref)
        return result == "running" or (result == "none" and time.monotonic() < start_end)

    return is_running


def _check_run(job: Job, workflow: str, sha: str, where: str, ref: str | None = None) -> None:
    result = job.forge.run_result(workflow, sha, ref)
    if result == "success":
        return
    problem = {
        "none": f"has no run on {where}. Check its triggers",
        "running": f"is still running on {where}. Run this workflow again after it ends",
        "failure": f"failed on {where}. Correct it, then run this workflow again",
    }[result]
    raise ReleaseError(f"Cannot release {job.branch}: {workflow} {problem} (commit {sha})")


def _head(job: Job) -> str:
    head = remote.branch_commit(job.repo, job.branch)
    if head is None:
        raise ReleaseError(f"Cannot release {job.branch}: origin has no such branch")
    return head


def _unfinished_pr(job: Job) -> VersionPr | None:
    pr = job.forge.version_pr(job.branch)
    if pr is None or pr.state == "open":
        return pr
    return None if job.forge.release_state(pr.version) == "published" else pr


def _keep_or_close(job: Job, pr: VersionPr) -> VersionPr | None:
    if job.plan.asked and job.plan.asked != pr.version:
        reason = f"A person asked for {job.plan.asked}."
    elif job.forge.run_result(job.config.ci_workflow, pr.head) == "failure":
        reason = f"{job.config.ci_workflow} failed. This run starts again from {job.branch}."
    else:
        return pr
    job.forge.close_pr(pr, reason)
    # A full fetch can move the branch away from the commit that the plan is for.
    name = f"refs/remotes/origin/{version_branch(job.branch)}"
    git(job.repo, "update-ref", "-d", name)
    return None


def _cut(repo: Path, cut: Cut) -> None:
    line = f"{cut.line[0]}.{cut.line[1]}"
    start = remote.commit_of(repo, f"refs/tags/{cut.at.tag}") or ""
    if remote.commit_of(repo, f"refs/tags/lts/{line}") is None:
        # `git tag` would leave a local mark when the push fails.
        tag = (
            f"object {start}\ntype commit\ntag lts/{line}\n"
            f"tagger {git(repo, 'var', 'GIT_COMMITTER_IDENT')}\n\n"
            f"Start of the long-term support of {line}\n\nreason: {cut.reason}\n"
        )
        remote.push(repo, run(["git", "mktag"], repo, text=tag).strip(), f"refs/tags/lts/{line}")
    if remote.branch_commit(repo, f"release/{line}.x") is None:
        remote.push(repo, start, f"refs/heads/release/{line}.x", expected="")


def _open_version_pr(job: Job, head: str, version: Version) -> None:
    changes = change_list(job.repo, head, version)
    with _worktree(job.repo, head) as root:
        commit = _version_commit(job, root, version, changes)
    name = version_branch(job.branch)
    old = remote.branch_commit(job.repo, name) or ""
    remote.push(job.repo, commit, f"refs/heads/{name}", expected=old)
    job.forge.open_pr(job.branch, version, changes)


@contextmanager
def _worktree(repo: Path, commit: str) -> Generator[Path]:
    with tempfile.TemporaryDirectory(prefix="continuous-release-") as folder:
        root = Path(folder) / "tree"
        git(repo, "worktree", "add", "--quiet", "--detach", str(root), commit, env=remote.git_env())
        try:
            yield root
        finally:
            git(repo, "worktree", "remove", "--force", str(root))


def _version_commit(job: Job, root: Path, version: Version, changes: str) -> str:
    path = root / CHANGELOG
    before = path.read_text(encoding="utf-8", newline="") if path.exists() else ""
    text = insert(before, version, datetime.now(UTC).date(), changes)
    path.write_text(text, encoding="utf-8", newline="")
    set_version(root, job.config, version)
    if job.config.prepare is not None:
        old = "" if job.plan.last is None else str(job.plan.last)
        run_prepare(root, job.config.prepare, {"NEW_VERSION": str(version), "OLD_VERSION": old})
    git(root, "add", "--all")
    message = version_subject(version)
    git(root, "commit", "--quiet", "--allow-empty", "-m", message, env=remote.git_env())
    return git(root, "rev-parse", "HEAD")


def _merge(job: Job, pr: VersionPr) -> None:
    _check_run(job, job.config.ci_workflow, pr.head, f"the pull request #{pr.number}")
    if not _poll(job.waits, job.waits.merge_minutes, lambda: not job.forge.merge_pr(pr)):
        raise ReleaseError(
            f"Cannot merge the pull request #{pr.number} of {pr.version}: GitHub says that a "
            "required check or review is missing. Look at the pull request. Close it to start again"
        )


def _contains(repo: Path, head: str, commit: str) -> bool:
    try:
        git(repo, "merge-base", "--is-ancestor", commit, head)
    except CommandError:
        return False
    return True


def _end(job: Job) -> None:
    remote.fetch(job.repo)
    left = next_version(job.repo, _head(job))
    if left is not None:
        raise ReleaseError(
            f"Cannot delete {job.branch} after its support time: it holds changes for {left} that "
            "no release has. Run the workflow again"
        )
    remote.delete_branch(job.repo, job.branch)
