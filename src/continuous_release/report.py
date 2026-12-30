"""The Markdown that a person reads: the job summary and the alert."""

import os
import re

from continuous_release.forge import BODY_LIMIT
from continuous_release.plan import BranchPlan
from continuous_release.versions import Version

# The alert must fit in an issue, with its code block and its link complete.
_PROBLEM_LIMIT = BODY_LIMIT // 3


def plan_markdown(plans: list[BranchPlan], changes: dict[str, str]) -> str:
    """The plans as a table, with the change list of each version below it."""
    lines = ["## Release plan", "", "| Branch | Last | Next | Work |", "| --- | --- | --- | --- |"]
    for plan in plans:
        last, version = _text(plan.last), _text(plan.version)
        lines.append(f"| `{plan.branch}` | {last} | {version} | {_work(plan)} |")
    for plan in plans:
        if plan.branch in changes:
            title = f"### {plan.version} from `{plan.branch}`"
            # The groups of the change list are one level below this title.
            groups = re.sub(r"^###", "####", changes[plan.branch], flags=re.MULTILINE)
            lines += ["", title, "", groups or "No listed change."]
    return "\n".join(lines)


def alert_markdown(branch: str, problem: str) -> str:
    """The text of one alert, with a link to the run."""
    # An error can hold the output of a tool, so it must stay inside its code block.
    problem = problem[:_PROBLEM_LIMIT]
    longest = max((len(ticks) for ticks in re.findall(r"`+", problem)), default=0)
    fence = "`" * max(3, longest + 1)
    text = f"The release of `{branch}` failed:\n\n{fence}\n{problem}\n{fence}\n"
    names = ("GITHUB_REPOSITORY", "GITHUB_RUN_ID")
    repo, run = (os.environ.get(name) for name in names)
    if repo and run:
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        text += f"\nThe run: {server}/{repo}/actions/runs/{run}\n"
    return text


def _text(version: Version | None) -> str:
    return "none" if version is None else str(version)


def _work(plan: BranchPlan) -> str:
    parts = []
    if plan.refused:
        parts.append(f"Refused: {plan.refused}")
    if plan.notice:
        parts.append(plan.notice)
    if plan.cut:
        major, minor = plan.cut.line
        parts.append(f"Create `release/{major}.{minor}.x` from {plan.cut.at} ({plan.cut.reason})")
    if plan.version:
        parts.append(f"Release {plan.version}")
    if plan.ends:
        parts.append("Delete the branch, because its support is over")
    if plan.unfinished:
        parts.append("Finish an earlier run")
    # A line break or a pipe would end the cell.
    text = " ".join(". ".join(parts).split())
    return text.replace("|", "\\|") or "Nothing to do"
