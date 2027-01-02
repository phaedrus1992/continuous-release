"""Decides what each branch needs. Nothing here reads the clock, git, or the network."""

import calendar
import json
from dataclasses import dataclass, replace
from datetime import date
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator

from continuous_release.history import CutReason, LtsMark, branch_line
from continuous_release.versions import Version

_SCHEMA = "plan.schema.json"


@dataclass(frozen=True)
class BranchState:
    """What git says about one branch. `next` is the version that its commits ask for."""

    name: str
    last: Version | None
    next: Version | None


@dataclass(frozen=True)
class Cut:
    """An LTS branch to create for `line`, from the release `at`."""

    line: tuple[int, int]
    at: Version
    reason: CutReason


@dataclass(frozen=True)
class BranchPlan:
    """What one run does with one branch.

    `asked` is the version that a person gave. `unfinished` is true when an earlier run stopped,
    or when its alert is still open. `head` is the commit that the plan is for.
    """

    branch: str
    last: Version | None
    version: Version | None
    cut: Cut | None = None
    ends: bool = False
    refused: str | None = None
    notice: str | None = None
    asked: Version | None = None
    unfinished: bool = False
    head: str | None = None
    end: date | None = None
    commits: int | None = None

    @property
    def has_work(self) -> bool:
        """True when `cr release` has something to do for this branch."""
        return bool(self.version or self.cut or self.ends or self.refused or self.unfinished)


def support_end(cut: date, months: int) -> date:
    """The first day with no support. A day that the end month does not have becomes its last."""
    years, month = divmod(cut.month - 1 + months, 12)
    year = cut.year + years
    last_day = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(cut.day, last_day))


def plan_main(
    state: BranchState, marks: list[LtsMark], today: date, asked: Version | None
) -> BranchPlan:
    """Plan the release and the cut of the main branch."""
    plan = BranchPlan(state.name, state.last, asked or state.next, asked=asked)
    last = state.last
    if last is None:
        return plan if asked else replace(plan, notice=_first_release_notice(state.name))
    if asked is not None and asked <= last:
        return _refuse(
            plan,
            f"Cannot release {asked} from {state.name}: the last release is {last}. "
            "Ask for a higher version",
        )
    plan = replace(plan, cut=_cut(last, plan.version, marks, today))
    lts_line = plan.cut is not None or any(mark.line == last.line for mark in marks)
    if not lts_line or plan.version is None or plan.version.line != last.line:
        return plan
    # The LTS branch owns the patches of this line, so both branches can never make one version.
    minor = Version(last.major, last.minor + 1, 0)
    if asked is not None:
        return _refuse(
            plan,
            f"Cannot release {asked} from {state.name}: the patches of {last.major}.{last.minor} "
            f"belong to its LTS branch. Ask for {minor} or higher",
        )
    return replace(plan, version=minor)


def plan_lts(state: BranchState, mark: LtsMark | None, today: date, months: int) -> BranchPlan:
    """Plan the release and the end of one LTS branch."""
    line = branch_line(state.name)
    if line is None:
        raise ValueError(f"Cannot plan {state.name}: the name of an LTS branch is release/X.Y.x")
    plan = BranchPlan(state.name, state.last, state.next)
    text = f"{line[0]}.{line[1]}"
    if mark is None:
        return _refuse(
            plan,
            f"Cannot release {state.name}: the tag lts/{text} does not exist, so its support time "
            f"is not known. Create the annotated tag lts/{text} with the line `reason: quarter`",
        )
    end = support_end(mark.cut, months)
    plan = replace(plan, ends=today >= end, end=end)
    if state.last is None or state.last.line != line:
        return _refuse(
            plan,
            f"Cannot release {state.name}: its last release is {state.last}, not a {text} "
            f"version. Start the branch from a v{text}.Z tag",
        )
    if state.next is not None and state.next.line != line:
        return _refuse(
            plan,
            f"Cannot release {state.name}: its commits ask for {state.next}, and an LTS branch "
            "accepts a patch only. Revert the feature or the breaking change",
        )
    return plan


def to_json(plans: list[BranchPlan]) -> str:
    """The plans as JSON that matches `plan.schema.json`. Raises `ValueError` when it does not."""
    data = {"plans": [_plan_data(plan) for plan in plans]}
    schema = json.loads(files("continuous_release").joinpath(_SCHEMA).read_text(encoding="utf-8"))
    for error in Draft202012Validator(schema).iter_errors(data):
        raise ValueError(f"The plan does not match {_SCHEMA} at {error.json_path}: {error.message}")
    return json.dumps(data, indent=2)


def _plan_data(plan: BranchPlan) -> dict[str, Any]:
    cut = plan.cut
    return {
        "branch": plan.branch,
        "last": _text(plan.last),
        "version": _text(plan.version),
        "cut": cut
        and {"line": f"{cut.line[0]}.{cut.line[1]}", "at": str(cut.at), "reason": cut.reason},
        "ends": plan.ends,
        "refused": plan.refused,
        "notice": plan.notice,
        "unfinished": plan.unfinished,
        "work": plan.has_work,
        "end": None if plan.end is None else plan.end.isoformat(),
        "commits": plan.commits,
    }


def _text(version: Version | None) -> str | None:
    return None if version is None else str(version)


def _refuse(plan: BranchPlan, reason: str) -> BranchPlan:
    return replace(plan, version=None, cut=None, refused=reason)


def _first_release_notice(branch: str) -> str:
    return (
        f"{branch} has no release yet, so the version is not known. "
        "Run the workflow by hand with a version, such as 0.1.0, to make the first release"
    )


def _cut(last: Version, following: Version | None, marks: list[LtsMark], today: date) -> Cut | None:
    if last.major == 0 or any(mark.line == last.line for mark in marks):
        return None
    if not any(
        mark.reason == "quarter" and _quarter(mark.cut) == _quarter(today) for mark in marks
    ):
        return Cut(last.line, last, "quarter")
    if following is not None and following.major > last.major:
        return Cut(last.line, last, "major")
    return None


def _quarter(day: date) -> tuple[int, int]:
    return (day.year, (day.month - 1) // 3)
