"""Asks git-cliff for the next version and the change list."""

import json
import re
import sysconfig
from pathlib import Path

from continuous_release.commands import git, run
from continuous_release.history import all_releases, last_release
from continuous_release.versions import Version

_REVERTS = re.compile(r"^This reverts commit ([0-9a-f]{40})\b", re.MULTILINE)
_CONFIG = Path(__file__).with_name("cliff.toml")


class CliffError(Exception):
    """git-cliff cannot read the repo."""


def next_version(repo: Path, ref: str) -> Version | None:
    """The version that the commits of `ref` after its last release ask for.

    `None` when the branch has no release, or no releasing commit after it.
    """
    last = last_release(repo, ref)
    if last is None:
        _check_format(repo)
        return None
    span = _span(repo, ref, last)
    releases = json.loads(_cliff(repo, "--context", *span))
    if not any(release["commits"] for release in releases):
        return None
    return Version.parse(_cliff(repo, "--bumped-version", *span).strip())


def change_list(repo: Path, ref: str, version: Version) -> str:
    """The Markdown change groups of `version`, with no version heading."""
    span = _span(repo, ref, last_release(repo, ref))
    return _cliff(repo, "--tag", version.tag, *span).strip()


def _span(repo: Path, ref: str, last: Version | None) -> list[str]:
    if last is None:
        # git-cliff reads a range with no `..` as one commit ID, and takes its whole history.
        return [git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")]
    # git-cliff also counts the tags outside the range, such as a newer patch of an LTS branch.
    others = "|".join(v.tag.replace(".", "[.]") for v in all_releases(repo) if v != last)
    ignored = ["--ignore-tags", f"^({others})$"] if others else []
    span = f"{last.tag}..{ref}"
    skipped = [f"--skip-commit={commit}" for commit in sorted(_reverted(repo, span))]
    return [*ignored, *skipped, span]


def _reverted(repo: Path, span: str) -> set[str]:
    """The commits of `span` that count for nothing, because a later commit of `span` says so."""
    # An LTS branch with a feature can release again after a revert, so the feature must not count.
    log = git(repo, "log", "--topo-order", "--format=%H%x00%B%x00", span).split("\0")
    messages = {
        commit.strip(): message for commit, message in zip(log[::2], log[1::2], strict=False)
    }
    targets = {
        commit: _REVERTS.findall(message)
        for commit, message in messages.items()
        if message.lower().startswith(("revert", "reapply"))
    }
    gone: set[str] = set()
    for commit, reverted in targets.items():
        if commit not in gone:
            gone.update(reverted)
    for commit, reverted in targets.items():
        firsts = [first for revert in reverted for first in targets.get(revert, [])]
        # The change that comes back is in the span too, and it must not be in the list twice.
        if messages[commit].startswith("Reapply") and messages.keys() & firsts:
            gone.add(commit)
    return gone


def _cliff(repo: Path, *args: str) -> str:
    _check_format(repo)
    program = Path(sysconfig.get_path("scripts")) / "git-cliff"
    return run(
        [str(program), "--offline", "--config", str(_CONFIG), *args], repo, {"NO_COLOR": "1"}
    )


def _check_format(repo: Path) -> None:
    found = git(repo, "rev-parse", "--show-object-format")
    if found != "sha1":
        raise CliffError(
            f"Cannot read the history of {repo}: the repo uses the {found} object format, and "
            "git-cliff reads SHA-1 only. Convert the repo to SHA-1"
        )
