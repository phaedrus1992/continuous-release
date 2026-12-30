"""The `cr` command."""

import argparse
import os
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NoReturn

from continuous_release import release, remote
from continuous_release.cliff import CliffError, change_list
from continuous_release.commands import CommandError, git
from continuous_release.config import ConfigError, load_config
from continuous_release.forge import Forge, ForgeError, GhForge
from continuous_release.history import branch_line
from continuous_release.messages import check_message
from continuous_release.plan import BranchPlan, to_json
from continuous_release.release import Job, ReleaseError, Waits
from continuous_release.report import alert_markdown, plan_markdown
from continuous_release.survey import MAIN, has_unfinished_release, plan_branch, release_branches
from continuous_release.version_files import VersionFileError
from continuous_release.versions import Version

ALL = "all"
# The release job has two waits for CI and one for the publish run, and ends at 350 minutes.
WAITS = Waits(poll_seconds=20, ci_minutes=90, publish_minutes=120)
ERRORS = (
    *(CliffError, CommandError, ConfigError, ForgeError, ReleaseError, VersionFileError),
    *(ValueError, KeyError, OSError),
)
PHASES = {"propose": release.propose, "land": release.land, "publish": release.publish}
WAIT_FOR = {"ci": release.wait_for_ci, "publish": release.wait_for_publish}
PLAN_HELP = """\
The JSON is one object with the list `plans`, one item for each branch:
  branch: the name of the branch
  last: the last release of the branch, or null
  version: the version to release, or null for no release
  cut: the LTS branch to create, or null. It holds `line`, `at` (the release that the branch
    starts from), and `reason` (quarter or major)
  ends: true when the support of the LTS branch is over
  refused: the reason that the run cannot release this branch, or null
  notice: a message that is not a failure, or null
  unfinished: true when an earlier run stopped, or when its alert is still open
  work: true when `cr release` has something to do for this branch

Example:
{"plans": [{"branch": "main", "last": "2.4.1", "version": "2.5.0",
  "cut": {"line": "2.4", "at": "2.4.1", "reason": "quarter"}, "ends": false,
  "refused": null, "notice": null, "unfinished": false, "work": true}]}
"""


def main(argv: Sequence[str] | None = None) -> int:
    """Run `cr`. Returns 0 when done and 1 when refused or failed. Bad usage exits with 2."""
    parser = _parser()
    args = parser.parse_args(argv)
    if getattr(args, "version", None) is not None and args.branch not in {MAIN, ALL}:
        parser.error(f"--version applies to {MAIN} only, got --branch {args.branch}")
    if args.repo is None and args.needs_repo:
        parser.error("GITHUB_REPOSITORY is not set. Set it to OWNER/NAME")
    try:
        return args.command(args)
    except ERRORS as error:
        print(f"cr: {error}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cr", description="Release a project every week.")
    parser.set_defaults(repo=os.environ.get("GITHUB_REPOSITORY"), needs_repo=True)
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    plan = commands.add_parser(
        "plan",
        help="show what a run would do, and write nothing",
        epilog=PLAN_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    plan.add_argument("--branch", type=_branch_or_all, default=ALL, help="default: all")
    plan.add_argument("--version", type=_version, help=f"the version to release from {MAIN}")
    plan.add_argument("--json", action="store_true", help="print JSON, not Markdown")
    plan.set_defaults(command=_plan)

    make = commands.add_parser("release", help="release one branch")
    make.add_argument("--branch", type=_branch, required=True)
    make.add_argument("--version", type=_version, help=f"the version to release from {MAIN}")
    make.add_argument("--phase", choices=PHASES, help="default: all phases, with the waits")
    make.set_defaults(command=_release)

    wait = commands.add_parser("wait", help="wait for a workflow run between two phases")
    wait.add_argument("--branch", type=_branch, required=True)
    wait.add_argument("--for", dest="target", choices=WAIT_FOR, required=True)
    wait.set_defaults(command=_wait)

    alert = commands.add_parser("alert", help="open the alert issue, or add a comment to it")
    alert.add_argument("--branch", type=_branch_or_all, required=True)
    alert.add_argument("--text-env", required=True, help="the variable that holds the text")
    alert.set_defaults(command=_alert)

    check = commands.add_parser("check-messages", help="check the commit messages of a range")
    check.add_argument("range", help="such as BASE..HEAD")
    check.set_defaults(command=_check_messages, needs_repo=False)

    highest = commands.add_parser(
        "is-highest", help="print true when origin has no higher release tag"
    )
    highest.add_argument("tag", type=_version)
    highest.set_defaults(command=_is_highest, needs_repo=False)
    return parser


def _branch(text: str) -> str:
    if text != MAIN and branch_line(text) is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not {MAIN} or release/X.Y.x")
    return text


def _branch_or_all(text: str) -> str:
    return text if text == ALL else _branch(text)


def _version(text: str) -> Version:
    try:
        return Version.parse(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _today() -> date:
    return datetime.now(UTC).date()


def _plan(args: argparse.Namespace) -> int:
    repo = Path.cwd()
    forge = GhForge(args.repo)
    remote.fetch(repo)
    config = load_config(repo)
    plans = []
    for branch in release_branches(repo) if args.branch == ALL else [args.branch]:
        asked = args.version if branch == MAIN else None
        plan = plan_branch(repo, config, branch, _today(), asked)
        unfinished = has_unfinished_release(repo, forge, branch) or forge.alert_open(branch)
        plans.append(replace(plan, unfinished=unfinished))
    if args.json:
        print(to_json(plans))
        return 0
    changes = {
        plan.branch: change_list(repo, f"refs/remotes/origin/{plan.branch}", plan.version)
        for plan in plans
        if plan.version is not None
    }
    print(plan_markdown(plans, changes))
    return 0


def _release(args: argparse.Namespace) -> int:
    app = os.environ.get("CR_APP_SLUG")
    if not app:
        _bad_usage("CR_APP_SLUG is not set. Set it to the slug of the GitHub App")
    forge = GhForge(args.repo, app)
    try:
        version = _run_phases(args, forge)
    except ERRORS as error:
        print(f"cr: {error}", file=sys.stderr)
        forge.raise_alert(args.branch, alert_markdown(args.branch, str(error)))
        # The workflow raises the alert itself when this line is missing.
        _set_output("alerted", "true")
        return 1
    if args.phase in {None, "publish"}:
        forge.clear_alert(args.branch)
        print(f"{args.branch}: " + (f"released {version}" if version else "no new release"))
        if args.version is not None and version != args.version:
            print(f"An earlier run was not finished. Run again to release {args.version}")
    return 0


def _run_phases(args: argparse.Namespace, forge: Forge) -> Version | None:
    job = _job(args.branch, args.version, forge)
    if args.phase is not None:
        return PHASES[args.phase](job)
    return release.release_branch(job.repo, forge, job.config, job.plan, job.waits)


def _wait(args: argparse.Namespace) -> int:
    WAIT_FOR[args.target](_job(args.branch, None, GhForge(args.repo)))
    return 0


def _job(branch: str, asked: Version | None, forge: Forge) -> Job:
    repo = Path.cwd()
    remote.fetch(repo)
    config = load_config(repo)
    plan: BranchPlan = plan_branch(repo, config, branch, _today(), asked)
    return Job(repo, forge, config, plan, WAITS)


def _alert(args: argparse.Namespace) -> int:
    text = os.environ.get(args.text_env)
    if not text:
        _bad_usage(f"{args.text_env} is not set. Set it to the text of the alert")
    # A failure of the whole run has no branch, and the next good run of main clears it.
    branch = MAIN if args.branch == ALL else args.branch
    GhForge(args.repo).raise_alert(branch, alert_markdown(branch, text))
    return 0


def _check_messages(args: argparse.Namespace) -> int:
    log = git(Path.cwd(), "log", "--format=%h%x00%B%x00", "--end-of-options", args.range)
    parts = log.split("\0")
    bad = 0
    for commit, message in zip(parts[::2], parts[1::2], strict=False):
        problem = check_message(message)
        if problem is not None:
            bad += 1
            print(f"commit {commit.strip()}: {problem}", file=sys.stderr)
    return 1 if bad else 0


def _is_highest(args: argparse.Namespace) -> int:
    others = remote.origin_releases(Path.cwd())
    print("true" if all(args.tag >= other for other in others) else "false")
    return 0


def _bad_usage(problem: str) -> NoReturn:
    print(f"cr: {problem}", file=sys.stderr)
    raise SystemExit(2)


def _set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with Path(path).open("a", encoding="utf-8") as output:
            output.write(f"{name}={value}\n")
