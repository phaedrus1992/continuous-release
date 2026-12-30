"""Reads and writes the refs of origin."""

import base64
import os
from pathlib import Path

from continuous_release.commands import CommandError, git
from continuous_release.history import tag_versions
from continuous_release.versions import Version


def git_env() -> dict[str, str]:
    """Settings for a git command that commits, or that talks to origin.

    The token goes through the environment, so no command line and no file holds it.
    """
    # A hook of the project could read the token or stop the release.
    settings: list[tuple[str, str]] = [("core.hooksPath", os.devnull)]
    token = os.environ.get("GH_TOKEN")
    if token:
        login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        header = "http.https://github.com/.extraheader"
        # A checkout can store its own header, and GitHub refuses a request with two of them. An
        # empty value starts the list again.
        settings += [(header, ""), (header, f"AUTHORIZATION: basic {login}")]
    env = {"GIT_CONFIG_COUNT": str(len(settings)), "GIT_TERMINAL_PROMPT": "0"}
    for at, (key, value) in enumerate(settings):
        env |= {f"GIT_CONFIG_KEY_{at}": key, f"GIT_CONFIG_VALUE_{at}": value}
    return env


def fetch(repo: Path) -> None:
    """Make the branches of origin match, and get its tags. A tag deleted on origin stays."""
    branches = "+refs/heads/*:refs/remotes/origin/*"
    git(repo, "fetch", "--prune", "--force", "--tags", "origin", branches, env=git_env())


def origin_releases(repo: Path) -> list[Version]:
    """Every release tag that origin has now. A shallow clone is enough."""
    lines = git(repo, "ls-remote", "--tags", "--refs", "origin", "v*", env=git_env()).splitlines()
    return tag_versions("\n".join(line.partition("refs/tags/")[2] for line in lines))


def push(repo: Path, source: str, ref: str, expected: str | None = None) -> None:
    """Push the object `source` to the full name `ref`.

    With `expected`, the push replaces `ref`, and only while origin still has that commit there.
    An empty `expected` means that origin has no such ref.
    """
    if not source:
        raise ValueError(f"Cannot push to {ref}: the source is empty. Use delete_branch to delete")
    _push(repo, f"{source}:{ref}", [] if expected is None else [_lease(ref, expected)])


def commit_of(repo: Path, ref: str) -> str | None:
    """The commit that `ref` names, or `None` when the ref does not exist."""
    try:
        return git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    except CommandError as error:
        if error.status == 1:
            return None
        raise


def contains(repo: Path, head: str, commit: str) -> bool:
    """True when the history of `head` holds `commit`."""
    try:
        git(repo, "merge-base", "--is-ancestor", commit, head)
    except CommandError as error:
        if error.status == 1:
            return False
        raise
    return True


def tracking_ref(branch: str) -> str:
    """The local name of `branch` of origin."""
    return f"refs/remotes/origin/{branch}"


def branch_commit(repo: Path, branch: str) -> str | None:
    """The head of `branch` on origin at the last fetch."""
    return commit_of(repo, tracking_ref(branch))


def delete_branch(repo: Path, branch: str) -> None:
    """Delete `branch` from origin, unless someone pushed to it after the last fetch."""
    head = branch_commit(repo, branch)
    if head is None:
        return
    ref = f"refs/heads/{branch}"
    try:
        _push(repo, f":{ref}", [_lease(ref, head)])
    except CommandError:
        fetch(repo)
        # GitHub can delete the branch of a merged pull request at the same moment.
        if branch_commit(repo, branch) is not None:
            raise


def _lease(ref: str, expected: str) -> str:
    return f"--force-with-lease={ref}:{expected}"


def _push(repo: Path, refspec: str, options: list[str]) -> None:
    git(repo, "push", "--quiet", *options, "origin", refspec, env=git_env())
