"""Drives one branch from its plan to a published release.

Each step reads the state before it writes, so a second run continues a run that stopped.
An app token can expire before a CI run ends, so the phases `propose`, `land`, and `publish` never
wait for a workflow run. The wait functions only read, and need no app token.
"""

import sys
import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from continuous_release import remote
from continuous_release.changelog import extract, insert, remove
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
from continuous_release.history import last_release
from continuous_release.plan import BranchPlan, Cut
from continuous_release.survey import has_unfinished_release, unreadable_commits, untagged_versions
from continuous_release.version_files import run_prepare, set_version
from continuous_release.versions import Version

CHANGELOG = "CHANGELOG.md"
# A wait reads GitHub for hours, so a few failures in a row must not end it.
_READ_FAILURES = 5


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
    """One branch and its plan. The plan comes from the refs of the last fetch.

    `proposed` is the version that `propose` returned, for the phases after it.
    """

    repo: Path
    forge: Forge
    config: Config
    plan: BranchPlan
    waits: Waits
    proposed: Version | None = None

    @property
    def branch(self) -> str:
        return self.plan.branch


def release_branch(job: Job) -> Version | None:
    """Run every phase for one branch. Returns the released version, if any."""
    wait_for_head(job)
    job = replace(job, proposed=propose(job))
    wait_for_ci(job)
    land(job)
    wait_for_publish(job)
    return publish(job)


def propose(job: Job) -> Version | None:
    """Cut the LTS branch that is due, and open the version PR. Returns the version of that PR."""
    plan = job.plan
    pr = _unfinished_pr(job)
    if pr is not None and (problem := _abandoned(job, pr)):
        print(
            f"{job.branch}: this run drops the merged pull request #{pr.number}, because {problem}"
        )
        pr = None
    # A second try of the same manual run asks for the version that the first try tagged.
    if plan.refused and plan.asked and (pr is None or pr.version != plan.asked):
        raise ReleaseError(plan.refused)
    if pr is not None and pr.state == "open":
        pr = _keep_or_close(job, pr)
    if pr is not None:
        return pr.version
    if plan.refused:
        raise ReleaseError(plan.refused)
    _check_head(job)
    if plan.cut is not None:
        _cut(job.repo, plan.cut)
    if plan.version is not None:
        _open_version_pr(job, plan.version)
    else:
        # A branch with no pull request would look like an unfinished release for ever.
        remote.delete_branch(job.repo, version_branch(job.branch))
    return plan.version


def land(job: Job) -> None:
    """Merge the version PR, make the draft release, and push the tag."""
    pr = _merged_pr(job)
    if pr is None:
        return
    remote.delete_branch(job.repo, version_branch(job.branch))
    tagged = remote.commit_of(job.repo, f"refs/tags/{pr.version.tag}")
    if tagged is None:
        # A person can merge the pull request before its CI ends.
        _check_version_ci(job, pr)
    if job.forge.release_state(pr.version) == "none":
        job.forge.draft_release(pr.version, pr.head, _notes(job.repo, pr))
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
    is_abandoned = pr is not None and _abandoned(job, pr) is not None
    if pr is None or is_abandoned:
        _check_proposed(job)
    if pr is None and has_unfinished_release(job.repo, job.forge, job.branch):
        raise ReleaseError(
            f"A release of {job.branch} is not finished, and it has no version pull request of "
            f"this app. Delete the branch {version_branch(job.branch)} when it exists. When the "
            "last release tag has a draft, publish that draft by hand"
        )
    released = None if pr is None or is_abandoned else _publish_draft(job, pr)
    # The tag of the asked version is there now, so its plan is refused for that reason alone.
    if job.plan.refused and not job.plan.asked:
        raise ReleaseError(job.plan.refused)
    if job.plan.ends and not job.plan.refused:
        _end(job)
    return released


def _merged_pr(job: Job) -> VersionPr | None:
    """The merged version PR that has no published release. Merges an open one first."""
    pr = _unfinished_pr(job)
    if pr is None or (job.proposed is None and _abandoned(job, pr)):
        _check_proposed(job)
        return None
    if pr.state == "open":
        _merge(job, pr)
        remote.fetch(job.repo)
    elif problem := _abandoned(job, pr):
        raise ReleaseError(
            f"Cannot release {pr.version}: someone merged the pull request #{pr.number}, but "
            f"{problem}. Correct {job.branch}. The next run makes a new version commit"
        )
    if not remote.contains(job.repo, _head(job), pr.head):
        raise ReleaseError(
            f"Cannot tag {pr.version}: {job.branch} does not contain the version commit "
            f"{pr.head} of the pull request #{pr.number}. Allow only a merge commit for a pull "
            "request in the repo settings, then merge the version commit into the branch"
        )
    return pr


def _publish_draft(job: Job, pr: VersionPr) -> Version:
    if pr.state == "open":
        raise ReleaseError(
            f"Cannot publish {pr.version}: the pull request #{pr.number} is not merged. "
            "Run the workflow again"
        )
    tag = pr.version.tag
    if job.config.publish_workflow is not None:
        _check_run(job, job.config.publish_workflow, pr.head, f"the tag {tag}", tag)
    # An older line can release after a newer one, so the tags of origin decide now.
    highest = max(remote.origin_releases(job.repo), default=pr.version)
    job.forge.publish_release(pr.version, latest=pr.version >= highest)
    return pr.version


def end_of(minutes: int) -> float:
    """The moment on the monotonic clock that is `minutes` from now."""
    return time.monotonic() + minutes * 60


def wait_for_head(job: Job, end: float | None = None) -> None:
    """Wait until CI on the commit of the plan ends, when the plan releases a version.

    The wait stops at `end`, or after the CI limit when there is no `end`.
    """
    if job.plan.version is None:
        return
    head = _planned_head(job)
    is_running = _running(job, job.config.ci_workflow, head, job.branch)
    if not _wait(job.waits, end or end_of(job.waits.ci_minutes), is_running):
        raise _ci_is_slow(job, head)


def is_replaced(job: Job, end: float | None = None) -> bool:
    """True when a newer push to the branch cancelled CI on the commit of the plan."""
    if job.plan.version is None:
        return False
    head = _planned_head(job)
    answers = [False]

    def read() -> bool:
        if job.forge.run_result(job.config.ci_workflow, head, job.branch) == "cancelled":
            remote.fetch(job.repo)
            answers.append(_head(job) != head)
        return False

    _wait(job.waits, end or end_of(job.waits.ci_minutes), read)
    return answers[-1]


def wait_for_ci(job: Job) -> None:
    """Wait until CI on the version commit ends. Returns at once when there is none."""
    name = version_branch(job.branch)
    head = remote.branch_commit(job.repo, name)
    if head is None:
        # A person can merge the pull request before its CI ends, and GitHub deletes the branch.
        merged = untagged_versions(job.repo, remote.tracking_ref(job.branch))
        if not merged:
            return
        head = merged[0][0]
    is_running = _running(job, job.config.ci_workflow, head, name)

    def is_busy() -> bool:
        # A required check of the pull request can come from another workflow.
        return is_running() or job.forge.runs_active(head)

    if not _wait(job.waits, end_of(job.waits.ci_minutes), is_busy) and is_running():
        raise _ci_is_slow(job, head)


def wait_for_publish(job: Job) -> None:
    """Wait until the publish workflow of a tag that `land` pushed ends."""
    workflow = job.config.publish_workflow
    version = last_release(job.repo, _head(job))
    if workflow is None or version is None:
        return
    head = _tag_commit(job.repo, version)
    if subject_version(git(job.repo, "log", "-1", "--format=%s", head)) != version:
        return
    if job.forge.release_state(version) == "published":
        return
    is_running = _running(job, workflow, head, version.tag)
    if not _wait(job.waits, end_of(job.waits.publish_minutes), is_running):
        raise ReleaseError(
            f"{workflow} did not end on the tag {version.tag} in {job.waits.publish_minutes} "
            "minutes. Look at that run, then run the workflow again"
        )


def _wait(waits: Waits, end: float, is_busy: Callable[[], bool]) -> bool:
    """Like `_poll`, but a read that fails a few times in a row counts as busy."""
    failures = 0

    def is_busy_or_failed() -> bool:
        nonlocal failures
        try:
            busy = is_busy()
        except CommandError as error:
            failures += 1
            if failures >= _READ_FAILURES:
                raise
            print(f"cr: the wait goes on after a failed read: {error}", file=sys.stderr)
            return True
        failures = 0
        return busy

    return _poll(waits, end, is_busy_or_failed)


def _ci_is_slow(job: Job, head: str) -> ReleaseError:
    return ReleaseError(
        f"{job.config.ci_workflow} did not end on {head} of {job.branch} in "
        f"{job.waits.ci_minutes} minutes. Look at that run, then run the workflow again"
    )


def _poll(waits: Waits, end: float, is_busy: Callable[[], bool]) -> bool:
    """Ask until `is_busy` is false. Returns `False` when the time is over."""
    while is_busy():
        if time.monotonic() >= end:
            return False
        time.sleep(waits.poll_seconds)
    return True


def _running(job: Job, workflow: str, sha: str, ref: str) -> Callable[[], bool]:
    start_end = end_of(job.waits.start_minutes)

    def is_running() -> bool:
        result = job.forge.run_result(workflow, sha, ref)
        return result == "running" or (result == "none" and time.monotonic() < start_end)

    return is_running


def _check_run(job: Job, workflow: str, sha: str, where: str, ref: str) -> None:
    result = job.forge.run_result(workflow, sha, ref)
    if result == "success":
        return
    problem = {
        "none": f"has no run on {where}. Check its triggers",
        "running": f"is still running on {where}. Run this workflow again after it ends",
        "failure": f"failed on {where}. Correct it, then run this workflow again",
        "cancelled": f"was cancelled on {where}. Start that run again, then run this workflow again",
    }[result]
    raise ReleaseError(f"Cannot release {job.branch}: {workflow} {problem} (commit {sha})")


def _check_head(job: Job) -> None:
    if job.plan.version is not None:
        where = f"the head of {job.branch}"
        _check_run(job, job.config.ci_workflow, _planned_head(job), where, job.branch)


def _check_version_ci(job: Job, pr: VersionPr) -> None:
    where = f"the pull request #{pr.number}"
    _check_run(job, job.config.ci_workflow, pr.head, where, version_branch(job.branch))


def _check_proposed(job: Job) -> None:
    version = job.proposed
    if version is not None and job.forge.release_state(version) != "published":
        raise ReleaseError(
            f"Cannot release {version} from {job.branch}: its pull request is gone. Someone closed "
            "it during the run. Run the workflow again to start again"
        )


def _planned_head(job: Job) -> str:
    return job.plan.head or _head(job)


def _tag_commit(repo: Path, version: Version) -> str:
    commit = remote.commit_of(repo, f"refs/tags/{version.tag}")
    if commit is None:
        raise ReleaseError(f"Cannot find the tag {version.tag}. Run the workflow again")
    return commit


def _notes(repo: Path, pr: VersionPr) -> str:
    try:
        return extract(git(repo, "show", f"{pr.head}:{CHANGELOG}"), pr.version)
    except KeyError:
        # The merged commit cannot change, and the release must not stop for ever.
        text = f"The change list of {pr.version} is missing from {CHANGELOG}."
        print(f"::warning::{text} Correct the text of the release by hand")
        return text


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


def _abandoned(job: Job, pr: VersionPr) -> str | None:
    """The reason that a merged version can never get its tag, or `None` when it still can."""
    is_tagged = remote.commit_of(job.repo, f"refs/tags/{pr.version.tag}") is not None
    # A person who pushes the tag by hand accepts the version.
    return None if pr.state == "open" or is_tagged else _ci_problem(job, pr)


def _ci_problem(job: Job, pr: VersionPr) -> str | None:
    workflow = job.config.ci_workflow
    problem = {
        "failure": "failed",
        "cancelled": "was cancelled",
        "none": "has no run",
    }.get(job.forge.run_result(workflow, pr.head, version_branch(job.branch)))
    return None if problem is None else f"{workflow} {problem} on its version commit {pr.head}"


def _keep_or_close(job: Job, pr: VersionPr) -> VersionPr | None:
    if job.plan.asked and job.plan.asked != pr.version:
        reason = f"A person asked for {job.plan.asked}."
    elif _has_conflict(job, pr):
        reason = f"It conflicts with {job.branch}. This run starts again from there."
    elif problem := _ci_problem(job, pr):
        reason = f"{problem}. This run starts again from {job.branch}."
    else:
        return pr
    _check_head(job)
    job.forge.close_pr(pr, reason)
    # A full fetch can move the branch away from the commit that the plan is for.
    git(job.repo, "update-ref", "-d", remote.tracking_ref(version_branch(job.branch)))
    return None


def _has_conflict(job: Job, pr: VersionPr) -> bool:
    found: list[bool | None] = []

    def is_unknown() -> bool:
        found.append(job.forge.has_conflict(pr))
        return found[-1] is None

    # GitHub starts to compute the answer at the first question.
    _poll(job.waits, end_of(1), is_unknown)
    return found[-1] is True


def _cut(repo: Path, cut: Cut) -> None:
    line = f"{cut.line[0]}.{cut.line[1]}"
    start = _tag_commit(repo, cut.at)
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


def _open_version_pr(job: Job, version: Version) -> None:
    head = _planned_head(job)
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
    for dropped in _abandoned_versions(job):
        before = remove(before, dropped)
    text = insert(before, version, datetime.now(UTC).date(), changes)
    path.write_text(text, encoding="utf-8", newline="")
    set_version(root, job.config, version)
    if job.config.prepare is not None:
        old = "" if job.plan.last is None else str(job.plan.last)
        run_prepare(root, job.config.prepare, {"NEW_VERSION": str(version), "OLD_VERSION": old})
        _check_section(path, version)
    git(root, "add", "--all")
    message = version_subject(version)
    git(root, "commit", "--quiet", "--allow-empty", "-m", message, env=remote.git_env())
    return git(root, "rev-parse", "HEAD")


def _abandoned_versions(job: Job) -> list[Version]:
    """The versions that this app committed to the branch, and that got no tag."""
    ours = _email(git(job.repo, "var", "GIT_COMMITTER_IDENT"))
    return [
        version
        for commit, version in untagged_versions(job.repo, _planned_head(job))
        # Another tool can leave version commits with no tag, and its sections must stay.
        if git(job.repo, "log", "-1", "--format=%ce", commit) == ours
    ]


def _email(identity: str) -> str:
    return identity.partition("<")[2].partition(">")[0]


def _check_section(path: Path, version: Version) -> None:
    try:
        extract(path.read_text(encoding="utf-8"), version)
    except (KeyError, OSError) as error:
        raise ReleaseError(
            f"Cannot release {version}: {CHANGELOG} has no section `## [{version}]` after the "
            "prepare script. Correct the script, so that it keeps that section"
        ) from error


def _merge(job: Job, pr: VersionPr) -> None:
    _check_version_ci(job, pr)
    if not _poll(job.waits, end_of(job.waits.merge_minutes), lambda: not job.forge.merge_pr(pr)):
        raise ReleaseError(
            f"Cannot merge the pull request #{pr.number} of {pr.version}: a required check or "
            f"review is missing, or {job.branch} did not stop to change. Look at the pull request. "
            "Close it to start again"
        )


def _end(job: Job) -> None:
    remote.fetch(job.repo)
    head = _head(job)
    left = next_version(job.repo, head)
    if left is not None:
        raise ReleaseError(
            f"Cannot delete {job.branch} after its support time: it holds changes for {left} that "
            "no release has. Run the workflow again"
        )
    last = last_release(job.repo, head)
    unread = [] if last is None else unreadable_commits(job.repo, f"{last.tag}..{head}")
    if unread:
        raise ReleaseError(
            f"Cannot delete {job.branch} after its support time: no release has the commits "
            f"{', '.join(commit for commit, _ in unread)}, because their messages are not "
            "readable. Delete the branch by hand, or add a commit of a releasing type"
        )
    remote.delete_branch(job.repo, job.branch)
