"""The `cr` command."""

import argparse
import os
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NoReturn

from continuous_release import prepare, release, remote
from continuous_release.cliff import CliffError, change_list
from continuous_release.commands import CommandError
from continuous_release.config import ConfigError, load_config
from continuous_release.forge import Forge, ForgeError, GhForge
from continuous_release.history import branch_line
from continuous_release.plan import BranchPlan, to_json
from continuous_release.prepare import PrepareError
from continuous_release.release import Job, ReleaseError, Waits
from continuous_release.report import alert_markdown, plan_markdown
from continuous_release.survey import (
    MAIN,
    Request,
    has_unfinished_release,
    is_over,
    plan_branch,
    release_branches,
    unreadable_commits,
)
from continuous_release.version_files import VersionFileError
from continuous_release.versions import Version

ALL = "all"
# The release job has two waits for CI and one for the publish run, and ends at 350 minutes.
# The branches share the hourly request limit of the workflow token, so a poll is slow.
WAITS = Waits(poll_seconds=60, ci_minutes=90, publish_minutes=120)
ERRORS = (
    CliffError,
    CommandError,
    ConfigError,
    ForgeError,
    PrepareError,
    ReleaseError,
    VersionFileError,
    ValueError,
    OSError,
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
  end: the first day with no support, such as 2027-02-28. It is null for main, and when
    the support time is not known
  commits: the count of commits since the last release, without merge commits, or null
    when the branch has no plan
  refused: the reason that the run cannot release this branch, or null
  notice: a message that is not a failure, or null
  unfinished: true when an earlier run stopped, or when its alert is still open
  work: true when `cr release` has something to do for this branch

Example:
{"plans": [{"branch": "main", "last": "2.4.1", "version": "2.5.0",
  "cut": {"line": "2.4", "at": "2.4.1", "reason": "quarter"}, "ends": false,
  "refused": null, "notice": null, "unfinished": false, "work": true,
  "end": null, "commits": 3}]}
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
    make.add_argument("--commit", type=_sha, help="release from this commit, not from the head")
    make.add_argument(
        "--proposed", type=_version, help="the version that the phase `propose` gave as its output"
    )
    make.add_argument("--prepared", type=Path, help="the folder that `cr prepare` wrote")
    make.set_defaults(command=_release)

    script = commands.add_parser(
        "prepare", help="run the prepare script, and write its changes as a patch"
    )
    script.add_argument("--branch", type=_branch, required=True)
    script.add_argument("--version", type=_version, help=f"the version to release from {MAIN}")
    script.add_argument("--out", type=Path, required=True, help="the folder for the patch")
    script.set_defaults(command=_prepare, needs_repo=False)

    wait = commands.add_parser("wait", help="wait for a workflow run between two phases")
    wait.add_argument("--branch", type=_branch, required=True)
    wait.add_argument("--version", type=_version, help=f"the version to release from {MAIN}")
    wait.add_argument(
        "--for",
        dest="target",
        choices=["head", *WAIT_FOR],
        required=True,
        help="CI on the branch head, CI on the version pull request, or the publish workflow",
    )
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


def _sha(text: str) -> str:
    if re.fullmatch(r"[0-9a-f]{40}", text) is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not a full commit ID")
    return text


def _today() -> date:
    return datetime.now(UTC).date()


def _plan(args: argparse.Namespace) -> int:
    repo = Path.cwd()
    forge = GhForge(args.repo)
    remote.fetch(repo)
    config = load_config(repo)
    branches = release_branches(repo, config, _today())
    if args.branch not in {ALL, *branches}:
        raise ValueError(f"Cannot plan {args.branch}: origin has no such branch. Correct the name")
    plans = []
    for branch in branches if args.branch == ALL else [args.branch]:
        request = Request(branch, args.version if branch == MAIN else None)
        try:
            plan = plan_branch(repo, config, request, _today())
            unfinished = has_unfinished_release(repo, forge, branch) or forge.alert_open(branch)
            plans.append(replace(plan, unfinished=unfinished))
        except ERRORS as error:
            # The release job of this branch raises the alert, and the other branches release.
            plans.append(BranchPlan(branch, None, None, refused=str(error)))
    if args.json:
        print(to_json(plans))
        return 0
    changes = {
        plan.branch: change_list(repo, plan.head or plan.branch, plan.version)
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
        return _fail(args.branch, forge, error)
    if args.phase in {None, "publish"}:
        _report(args, forge, version)
    return 0


def _report(args: argparse.Namespace, forge: Forge, version: Version | None) -> None:
    print(f"{args.branch}: " + (f"released {version}" if version else "no new release"))
    if args.version is not None and version != args.version:
        print(
            f"::warning::{args.version} is not released, because an earlier run was not finished. "
            "Run the workflow again"
        )
    try:
        forge.clear_alert(args.branch)
    except CommandError as error:
        # The release is out, so an issue that stays open is no failure of it.
        print(f"::warning::Cannot close the alert of {args.branch}. Close it by hand")
        print(f"cr: {error}", file=sys.stderr)


def _fail(branch: str, forge: Forge, error: Exception) -> int:
    print(f"cr: {error}", file=sys.stderr)
    forge.raise_alert(branch, alert_markdown(branch, str(error)))
    # The workflow raises the alert itself when this line is missing.
    _set_output("alerted", "true")
    return 1


def _prepare(args: argparse.Namespace) -> int:
    # The job of this command has no app token, and its checkout keeps no credential. The
    # command reads the refs that the checkout fetched.
    repo = Path.cwd()
    config = load_config(repo)
    if is_over(repo, config, args.branch, _today()):
        skipped = "the support of the branch is over"
    else:
        plan = plan_branch(repo, config, Request(args.branch, args.version), _today())
        skipped = prepare.write_patch(repo, config, plan, args.out)
    print(f"{args.branch}: " + (f"no patch, because {skipped}" if skipped else "patch written"))
    return 0


def _run_phases(args: argparse.Namespace, forge: Forge) -> Version | None:
    job = _job(Request(args.branch, args.version, args.commit), forge)
    if job is None:
        return None
    job = replace(job, prepared=args.prepared)
    if args.phase is None:
        return release.release_branch(job)
    version = PHASES[args.phase](replace(job, proposed=args.proposed))
    if args.phase == "propose" and version is not None:
        _set_output("proposed", str(version))
    return version


def _wait(args: argparse.Namespace) -> int:
    forge = GhForge(args.repo)
    try:
        if args.target == "head":
            _wait_for_head(args, forge)
        elif (job := _job(Request(args.branch, args.version), forge)) is not None:
            WAIT_FOR[args.target](job)
    except ERRORS as error:
        return _fail(args.branch, forge, error)
    return 0


def _wait_for_head(args: argparse.Namespace, forge: Forge) -> None:
    # A newer push can cancel CI again and again, so all the waits share one limit.
    end = release.end_of(WAITS.ci_minutes)
    while (job := _job(Request(args.branch, args.version), forge)) is not None:
        release.wait_for_head(job, end)
        if time.monotonic() >= end or not release.is_replaced(job, end):
            # A person can merge after the wait, so the next phase releases this commit.
            _set_output("commit", job.plan.head or "")
            return


def _job(request: Request, forge: Forge) -> Job | None:
    """The job of a branch, or `None` when an earlier run ended the support of that branch."""
    repo = Path.cwd()
    remote.fetch(repo)
    config = load_config(repo)
    if is_over(repo, config, request.branch, _today()):
        return None
    return Job(repo, forge, config, plan_branch(repo, config, request, _today()), WAITS)


def _alert(args: argparse.Namespace) -> int:
    text = os.environ.get(args.text_env)
    if not text:
        _bad_usage(f"{args.text_env} is not set. Set it to the text of the alert")
    # A failure of the whole run has no branch, and the next good run of main clears it.
    branch = MAIN if args.branch == ALL else args.branch
    GhForge(args.repo).raise_alert(branch, alert_markdown(branch, text))
    return 0


def _check_messages(args: argparse.Namespace) -> int:
    bad = unreadable_commits(Path.cwd(), args.range)
    for commit, problem in bad:
        print(f"commit {commit}: {problem}", file=sys.stderr)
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
