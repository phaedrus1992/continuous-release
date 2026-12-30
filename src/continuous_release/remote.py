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
    settings = {"core.hooksPath": os.devnull}
    token = os.environ.get("GH_TOKEN")
    if token:
        login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        settings["http.https://github.com/.extraheader"] = f"AUTHORIZATION: basic {login}"
    env = {"GIT_CONFIG_COUNT": str(len(settings)), "GIT_TERMINAL_PROMPT": "0"}
    for at, (key, value) in enumerate(settings.items()):
        env |= {f"GIT_CONFIG_KEY_{at}": key, f"GIT_CONFIG_VALUE_{at}": value}
    return env


def fetch(repo: Path) -> None:
    """Make the branches and the tags of the local repo match origin."""
    branches = "+refs/heads/*:refs/remotes/origin/*"
    git(repo, "fetch", "--prune", "--force", "--tags", "origin", branches, env=git_env())


def origin_releases(repo: Path) -> list[Version]:
    """Every release tag that origin has now. A shallow clone is enough."""
    lines = git(repo, "ls-remote", "--tags", "--refs", "origin", "v*", env=git_env()).splitlines()
    return tag_versions("\n".join(line.partition("refs/tags/")[2] for line in lines))


def push(repo: Path, source: str, ref: str, expected: str | None = None) -> None:
    """Push the object `source` to the full name `ref`. An empty `source` deletes `ref`.

    With `expected`, the push replaces `ref`, and only while origin still has that commit there.
    An empty `expected` means that origin has no such ref.
    """
    lease = [] if expected is None else [f"--force-with-lease={ref}:{expected}"]
    git(repo, "push", "--quiet", *lease, "origin", f"{source}:{ref}", env=git_env())


def commit_of(repo: Path, ref: str) -> str | None:
    """The commit that `ref` names, or `None` when the ref does not exist."""
    try:
        return git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    except CommandError:
        return None


def branch_commit(repo: Path, branch: str) -> str | None:
    """The head of `branch` on origin at the last fetch."""
    return commit_of(repo, f"refs/remotes/origin/{branch}")


def delete_branch(repo: Path, branch: str) -> None:
    """Delete `branch` from origin, unless someone pushed to it after the last fetch."""
    head = branch_commit(repo, branch)
    if head is None:
        return
    try:
        push(repo, "", f"refs/heads/{branch}", expected=head)
    except CommandError:
        fetch(repo)
        # GitHub can delete the branch of a merged pull request at the same moment.
        if branch_commit(repo, branch) is not None:
            raise
