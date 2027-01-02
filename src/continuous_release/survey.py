"""Reads the state of one branch from git and gives its plan."""

from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from continuous_release.cliff import next_version
from continuous_release.commands import git
from continuous_release.config import Config
from continuous_release.forge import Forge, subject_version, version_branch
from continuous_release.history import (
    LtsMark,
    all_releases,
    branch_line,
    last_release,
    lts_branches,
    lts_marks,
)
from continuous_release.messages import check_message
from continuous_release.plan import BranchPlan, BranchState, plan_lts, plan_main, support_end
from continuous_release.remote import branch_commit, commit_of, contains, tracking_ref
from continuous_release.versions import Version

MAIN = "main"
_SHOWN_COMMITS = 10


def release_branches(repo: Path, config: Config, today: date) -> list[str]:
    """Every branch that can release: `main`, then the LTS branches.

    The list also holds an LTS branch that origin lost before its support end. Its plan is an error,
    so a branch that a person deleted by accident does not stop with no signal.
    """
    found = lts_branches(repo)
    try:
        marks = lts_marks(repo)
    except ValueError:
        # The plan of the branch of that mark gives this error.
        return [MAIN, *found]
    main_line = _main_line(repo)
    lost = [
        _name(mark)
        for mark in marks
        if mark.line != main_line
        and _name(mark) not in found
        and today < support_end(mark.cut, config.lts_months)
    ]
    return [MAIN, *found, *lost]


def is_over(repo: Path, config: Config, branch: str, today: date) -> bool:
    """True when an earlier run deleted this LTS branch after its support end."""
    if branch == MAIN or branch_commit(repo, branch) is not None:
        return False
    marks = _marks_of(repo, branch)
    return bool(marks) and today >= support_end(marks[0].cut, config.lts_months)


@dataclass(frozen=True)
class Request:
    """What a run is for: a branch, the version that a person asked for, and a commit of it.

    With no `commit`, the plan is for the head of the branch at the last fetch.
    """

    branch: str
    asked: Version | None = None
    commit: str | None = None


def plan_branch(repo: Path, config: Config, request: Request, today: date) -> BranchPlan:
    """The plan of one branch, from the refs of the last fetch."""
    branch = request.branch
    head = _commit(repo, request)
    last = last_release(repo, head)
    state = BranchState(branch, last, next_version(repo, head))
    if branch == MAIN:
        marks = [mark for mark in lts_marks(repo) if not _is_unfinished(repo, mark, today, config)]
        plan = plan_main(state, marks, today, request.asked)
    else:
        marks = {_name(mark): mark for mark in _marks_of(repo, branch)}
        plan = plan_lts(state, marks.get(branch), today, config.lts_months)
    # Before the first release, git-cliff reads the whole history.
    span = head if last is None else f"{last.tag}..{head}"
    unread = unreadable_commits(repo, span)
    if unread:
        notices = [plan.notice, _unread_notice([commit for commit, _ in unread])]
        plan = replace(plan, notice=". ".join(text for text in notices if text))
    commits = int(git(repo, "rev-list", "--count", "--no-merges", span))
    return replace(plan, head=head, commits=commits)


def _unread_notice(commits: list[str]) -> str:
    shown = ", ".join(commits[:_SHOWN_COMMITS])
    if len(commits) > _SHOWN_COMMITS:
        shown += f" and {len(commits) - _SHOWN_COMMITS} more"
    return (
        "The change list can miss these commits. Each one has a subject that is not "
        "`type(scope): subject` with a known type, or a body that starts on the second line: "
        f"{shown}"
    )


def unreadable_commits(repo: Path, span: str) -> list[tuple[str, str]]:
    """The short ID and the problem of each commit in `span` that git-cliff cannot read."""
    layout = "--format=%h%x00%P%x00%B%x00"
    parts = git(repo, "log", layout, "--end-of-options", span).split("\0")
    found = []
    for commit, parents, message in zip(parts[::3], parts[1::3], parts[2::3], strict=False):
        problem = check_message(message, is_merge=" " in parents)
        if problem is not None:
            found.append((commit.strip(), problem))
    return found


def has_unfinished_release(repo: Path, forge: Forge, branch: str) -> bool:
    """True when an earlier run started a release of `branch` and did not finish it.

    A token that only reads contents is enough. It cannot see a draft, so each release that is not
    published counts.
    """
    if branch_commit(repo, version_branch(branch)) is not None:
        return True
    ref = tracking_ref(branch)
    last = last_release(repo, ref)
    if untagged_versions(repo, ref):
        return True
    if last is None or subject_version(_subjects(repo, "-1", last.tag)[0]) != last:
        return False
    return forge.release_state(last) != "published"


def untagged_versions(repo: Path, ref: str) -> list[tuple[str, Version]]:
    """The version commits of `ref` after its last release that have no tag, newest first."""
    last = last_release(repo, ref)
    span = ref if last is None else f"{last.tag}..{ref}"
    tagged = set(all_releases(repo))
    found = []
    for line in git(repo, "log", "--topo-order", "--format=%H %s", span).splitlines():
        commit, _, subject = line.partition(" ")
        version = subject_version(subject)
        if version is not None and version not in tagged and (last is None or version > last):
            found.append((commit, version))
    return found


def _commit(repo: Path, request: Request) -> str:
    head = branch_commit(repo, request.branch)
    if head is None:
        raise ValueError(
            f"Cannot plan {request.branch}: origin has no such branch. Correct the name. When it "
            "is an LTS branch that someone deleted, create it again from its last release tag, or "
            "delete its lts/X.Y tag to end the support"
        )
    if request.commit is None:
        return head
    if commit_of(repo, request.commit) is None or not contains(repo, head, request.commit):
        raise ValueError(
            f"Cannot plan {request.branch}: it does not contain the commit {request.commit}. "
            "Use a commit of the branch"
        )
    return request.commit


def _subjects(repo: Path, *span: str) -> list[str]:
    return git(repo, "log", "--format=%s", *span).splitlines()


def _is_unfinished(repo: Path, mark: LtsMark, today: date, config: Config) -> bool:
    # A run that stopped between the mark and the branch leaves a mark with no branch. main cannot
    # leave that line before a run creates the branch.
    return (
        mark.line == _main_line(repo)
        and branch_commit(repo, _name(mark)) is None
        and today < support_end(mark.cut, config.lts_months)
    )


def _main_line(repo: Path) -> tuple[int, int] | None:
    last = last_release(repo, tracking_ref(MAIN))
    return None if last is None else last.line


def _marks_of(repo: Path, branch: str) -> list[LtsMark]:
    line = branch_line(branch)
    return [] if line is None else lts_marks(repo, f"{line[0]}.{line[1]}")


def _name(mark: LtsMark) -> str:
    return f"release/{mark.line[0]}.{mark.line[1]}.x"
