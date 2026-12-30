"""The GitHub interface, and its implementation with the `gh` command."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from continuous_release.commands import CommandError, run
from continuous_release.versions import Version

RunResult = Literal["none", "running", "success", "failure", "cancelled"]
ReleaseState = Literal["none", "draft", "published"]

ALERT_LABEL = "release-alert"
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
_SUBJECT = "chore(release): "
# GitHub refuses a longer issue, pull request, or release text.
BODY_LIMIT = 60_000
_CUT_NOTE = "\n\nThe rest is in CHANGELOG.md."
_MERGE_CAN_WORK_LATER = re.compile(
    r"base branch policy prohibits the merge|required status checks? .*expected"
    r"|base branch was modified",
    re.IGNORECASE,
)


class ForgeError(Exception):
    """GitHub holds a state that a release cannot start from."""


@dataclass(frozen=True)
class VersionPr:
    """The pull request that writes one version. `head` is its version commit."""

    number: int
    head: str
    version: Version
    state: Literal["open", "merged"]


class Forge(Protocol):
    """The GitHub state that a release reads and writes."""

    def run_result(self, workflow: str, sha: str, ref: str) -> RunResult:
        """The result of `workflow` on `sha` of the branch or tag `ref`.

        The newest run of each event decides. A run by hand replaces a push run.
        """
        ...

    def runs_active(self, sha: str) -> bool:
        """True while a run of any workflow on `sha` is not complete."""
        ...

    def version_pr(self, branch: str) -> VersionPr | None:
        """The open version PR of `branch`, else the last merged one."""
        ...

    def open_pr(self, branch: str, version: Version, body: str) -> VersionPr:
        """Open the version PR from the pushed version branch."""
        ...

    def close_pr(self, pr: VersionPr, reason: str) -> None:
        """Close the PR with a comment, and delete its branch."""
        ...

    def has_conflict(self, pr: VersionPr) -> bool | None:
        """True when the base branch changed the same lines. `None` while GitHub computes it."""
        ...

    def merge_pr(self, pr: VersionPr) -> bool:
        """Merge with a merge commit.

        `False` when GitHub says that a check is still missing, or that the base branch moved.
        """
        ...

    def release_state(self, version: Version) -> ReleaseState:
        """The state of the GitHub release. A token with no write access cannot see a draft."""
        ...

    def draft_release(self, version: Version, sha: str, notes: str) -> None:
        """Create the draft release for the version commit `sha`."""
        ...

    def publish_release(self, version: Version, latest: bool) -> None:
        """Publish the draft, and set or refuse the `latest` mark."""
        ...

    def alert_open(self, branch: str) -> bool:
        """True while the alert issue of `branch` is open."""
        ...

    def raise_alert(self, branch: str, text: str) -> None:
        """Open the alert issue of `branch`, or add a comment to the open one."""
        ...

    def clear_alert(self, branch: str) -> None:
        """Close the alert issue of `branch` when one is open."""
        ...


def version_branch(branch: str) -> str:
    """The head branch of the version PR of `branch`."""
    return f"continuous-release/{branch}"


def version_subject(version: Version) -> str:
    """The subject of a version commit, and the title of its PR."""
    return f"{_SUBJECT}{version}"


def subject_version(message: str) -> Version | None:
    """The version that a version commit writes, or `None` for another commit."""
    subject = message.split("\n", 1)[0]
    if not subject.startswith(_SUBJECT):
        return None
    try:
        version = Version.parse(subject.removeprefix(_SUBJECT))
    except ValueError:
        return None
    return version if subject == version_subject(version) else None


class GhForge:
    """Calls `gh`, which takes its token from `GH_TOKEN`.

    With `app`, the slug of the GitHub App, only a version PR of that app counts.
    """

    def __init__(self, repo: str, app: str | None = None) -> None:
        if _REPO.fullmatch(repo) is None:
            raise ForgeError(f"Cannot use the repo {repo!r}: write it as OWNER/NAME")
        self._repo = repo
        self._app = app

    def run_result(self, workflow: str, sha: str, ref: str) -> RunResult:
        runs = self._runs(f"actions/workflows/{workflow}/runs", sha)
        # A push run and a pull request run of one commit can hold different jobs.
        newest = {
            "push" if item["event"] == "workflow_dispatch" else item["event"]: item
            for item in sorted(runs, key=lambda item: item["created_at"])
            if item["head_branch"] == ref and item["conclusion"] != "skipped"
        }.values()
        if not newest:
            return "none"
        if any(item["status"] != "completed" for item in newest):
            return "running"
        results = {item["conclusion"] for item in newest}
        if results <= {"success", "cancelled"}:
            return "cancelled" if "cancelled" in results else "success"
        return "failure"

    def runs_active(self, sha: str) -> bool:
        return any(item["status"] != "completed" for item in self._runs("actions/runs", sha))

    def version_pr(self, branch: str) -> VersionPr | None:
        owner = self._repo.split("/")[0]
        found = json.loads(
            self._gh(
                ["api", "--method", "GET", f"repos/{self._repo}/pulls"],
                *("-f", f"head={owner}:{version_branch(branch)}"),
                *("-f", f"base={branch}", "-f", "state=all", "-F", "per_page=100"),
            )
        )
        ours = [item for item in found if self._is_ours(item)]
        is_open = [item for item in ours if item["state"] == "open"]
        merged = sorted((item for item in ours if item["merged_at"]), key=lambda i: i["merged_at"])
        if not is_open and not merged:
            return None
        chosen = is_open[0] if is_open else merged[-1]
        number, head = chosen["number"], chosen["head"]["sha"]
        if not is_open:
            return self._merged(number)
        commit = json.loads(self._gh(["api", f"repos/{self._repo}/commits/{head}"]))
        version = subject_version(commit["commit"]["message"])
        if version is None:
            raise ForgeError(
                f"Cannot read the version of the pull request #{number}: its head commit is not "
                "a version commit. Close the pull request, and delete its branch"
            )
        self._check_pusher(number, version_branch(branch), head)
        return VersionPr(number, head, version, "open")

    def open_pr(self, branch: str, version: Version, body: str) -> VersionPr:
        made = self._post(
            "pulls",
            {
                "title": version_subject(version),
                "head": version_branch(branch),
                "base": branch,
                "body": _fit(body),
            },
        )
        return VersionPr(made["number"], made["head"]["sha"], version, "open")

    def close_pr(self, pr: VersionPr, reason: str) -> None:
        self._gh(
            ["pr", "close", str(pr.number), "--comment", reason, "--delete-branch"], *self._in_repo
        )

    def has_conflict(self, pr: VersionPr) -> bool | None:
        mergeable = json.loads(self._gh(["api", f"repos/{self._repo}/pulls/{pr.number}"]))[
            "mergeable"
        ]
        return None if mergeable is None else not mergeable

    def merge_pr(self, pr: VersionPr) -> bool:
        try:
            self._gh(
                ["pr", "merge", str(pr.number), "--merge", "--match-head-commit", pr.head],
                *self._in_repo,
            )
        except CommandError as error:
            if _MERGE_CAN_WORK_LATER.search(str(error)):
                return False
            raise
        return True

    def release_state(self, version: Version) -> ReleaseState:
        try:
            text = self._gh(["release", "view", version.tag, "--json", "isDraft"], *self._in_repo)
        except CommandError as error:
            if "release not found" in str(error):
                return "none"
            raise
        return "draft" if json.loads(text)["isDraft"] else "published"

    def draft_release(self, version: Version, sha: str, notes: str) -> None:
        self._post(
            "releases",
            {
                "tag_name": version.tag,
                "target_commitish": sha,
                "name": version.tag,
                "body": _fit(notes),
                "draft": True,
            },
        )

    def publish_release(self, version: Version, latest: bool) -> None:
        mark = "true" if latest else "false"
        self._gh(
            ["release", "edit", version.tag, "--draft=false", f"--latest={mark}"], *self._in_repo
        )

    def alert_open(self, branch: str) -> bool:
        return self._alert(branch) is not None

    def raise_alert(self, branch: str, text: str) -> None:
        number = self._alert(branch)
        if number is not None:
            command = ["issue", "comment", str(number), "--body-file", "-"]
        else:
            about = "A release of this project failed"
            self._gh(
                ["label", "create", ALERT_LABEL, "--force", "--color", "B60205"],
                *("--description", about),
                *self._in_repo,
            )
            title = _alert_title(branch)
            command = [
                "issue",
                "create",
                "--title",
                title,
                "--label",
                ALERT_LABEL,
                "--body-file",
                "-",
            ]
        self._gh(command, *self._in_repo, text=text)

    def clear_alert(self, branch: str) -> None:
        number = self._alert(branch)
        if number is not None:
            comment = f"The last run for {branch} was good."
            self._gh(["issue", "close", str(number), "--comment", comment], *self._in_repo)

    @property
    def _in_repo(self) -> tuple[str, str]:
        return ("--repo", self._repo)

    def _is_ours(self, item: dict[str, Any]) -> bool:
        if not self._is_here(item["head"]["repo"]):
            return False
        if self._app is None:
            return item["user"]["type"] == "Bot"
        return item["user"]["login"] == f"{self._app}[bot]"

    def _is_here(self, source: dict[str, Any] | None) -> bool:
        return source is not None and source["full_name"].lower() == self._repo.lower()

    def _check_pusher(self, number: int, name: str, head: str) -> None:
        # The app merges with no review, so a commit of another person must not get in this way.
        if self._app is None:
            return
        pushes = json.loads(
            self._gh(
                ["api", "--method", "GET", f"repos/{self._repo}/activity"],
                *("-f", f"ref=refs/heads/{name}", "-F", "per_page=100"),
            )
        )
        login = f"{self._app}[bot]"
        if not any(
            item["after"] == head and item["actor"] and item["actor"]["login"] == login
            for item in pushes
        ):
            raise ForgeError(
                f"Cannot use the pull request #{number}: {login} did not push its head commit "
                f"{head}. Look at that commit. Then close the pull request, and delete its branch"
            )

    def _merged(self, number: int) -> VersionPr | None:
        # A person can add a commit to the pull request before the merge.
        pages = self._pages(f"pulls/{number}/commits")
        for item in reversed([item for page in pages for item in page]):
            version = subject_version(item["commit"]["message"])
            if version is not None:
                return VersionPr(number, item["sha"], version, "merged")
        print(
            f"::warning::The merged pull request #{number} has no version commit, so it made no "
            "release. The run plans again"
        )
        return None

    def _runs(self, what: str, sha: str) -> list[dict[str, Any]]:
        """The workflow runs of `sha` in this repo. A fork can hold a run of the same commit."""
        pages = self._pages(what, "-f", f"head_sha={sha}")
        runs = [item for page in pages for item in page["workflow_runs"]]
        return [item for item in runs if self._is_here(item["head_repository"])]

    def _pages(self, what: str, *fields: str) -> list[Any]:
        command = ["api", "--method", "GET", "--paginate", "--slurp", f"repos/{self._repo}/{what}"]
        return json.loads(self._gh(command, *fields, "-F", "per_page=100"))

    def _alert(self, branch: str) -> int | None:
        command = ["issue", "list", "--label", ALERT_LABEL, "--state", "open", "--limit", "100"]
        issues = json.loads(self._gh(command, "--json", "number,title", *self._in_repo))
        title = _alert_title(branch)
        return next((item["number"] for item in issues if item["title"] == title), None)

    def _post(self, what: str, data: dict[str, Any]) -> dict[str, Any]:
        command = ["api", "--method", "POST", f"repos/{self._repo}/{what}", "--input", "-"]
        return json.loads(self._gh(command, text=json.dumps(data)) or "{}")

    def _gh(self, command: Sequence[str], *extra: str, text: str | None = None) -> str:
        env = {"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
        return run(["gh", *command, *extra], Path.cwd(), env, text)


def _alert_title(branch: str) -> str:
    return f"Release of {branch} failed"


def _fit(text: str) -> str:
    return text if len(text) <= BODY_LIMIT else text[:BODY_LIMIT] + _CUT_NOTE
