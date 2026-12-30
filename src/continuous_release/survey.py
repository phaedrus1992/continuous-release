"""Reads the state of one branch from git and gives its plan."""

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
from continuous_release.plan import BranchPlan, BranchState, plan_lts, plan_main, support_end
from continuous_release.remote import branch_commit
from continuous_release.versions import Version

MAIN = "main"


def release_branches(repo: Path) -> list[str]:
    """Every branch that can release: `main`, then the LTS branches."""
    return [MAIN, *lts_branches(repo)]


def plan_branch(
    repo: Path, config: Config, branch: str, today: date, asked: Version | None = None
) -> BranchPlan:
    """The plan of one branch, from the refs of the last fetch."""
    head = branch_commit(repo, branch)
    if head is None:
        raise ValueError(f"Cannot plan {branch}: origin has no such branch. Correct the name")
    state = BranchState(branch, last_release(repo, head), next_version(repo, head))
    marks = lts_marks(repo)
    if branch == MAIN:
        done = [mark for mark in marks if not _is_unfinished(repo, mark, today, config.lts_months)]
        return plan_main(state, done, today, asked)
    line = branch_line(branch)
    mark = next((mark for mark in marks if mark.line == line), None)
    return plan_lts(state, mark, today, config.lts_months)


def has_unfinished_release(repo: Path, forge: Forge, branch: str) -> bool:
    """True when an earlier run started a release of `branch` and did not finish it.

    A token that only reads contents is enough. It cannot see a draft, so each release that is not
    published counts.
    """
    if branch_commit(repo, version_branch(branch)) is not None:
        return True
    ref = f"refs/remotes/origin/{branch}"
    last = last_release(repo, ref)
    span = ref if last is None else f"{last.tag}..{ref}"
    started = {subject_version(line) for line in _subjects(repo, span)} - {None}
    if started - set(all_releases(repo)):
        return True
    if last is None or subject_version(_subjects(repo, "-1", last.tag)[0]) != last:
        return False
    return forge.release_state(last) != "published"


def _subjects(repo: Path, *span: str) -> list[str]:
    return git(repo, "log", "--format=%s", *span).splitlines()


def _is_unfinished(repo: Path, mark: LtsMark, today: date, months: int) -> bool:
    # A run that stopped between the mark and the branch leaves a mark with no branch.
    name = f"release/{mark.line[0]}.{mark.line[1]}.x"
    return branch_commit(repo, name) is None and today < support_end(mark.cut, months)
