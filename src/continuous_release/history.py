"""Reads the release tags, the LTS marks, and the LTS branches of a repo."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, cast

from continuous_release.commands import git
from continuous_release.versions import Version

CutReason = Literal["quarter", "major"]

_MARK = re.compile(r"lts/([0-9]{1,7}\.[0-9]{1,7})")
_REASON = re.compile(r"^reason: (quarter|major)$", re.MULTILINE)
_LTS_BRANCH = re.compile(r"release/([0-9]{1,7}\.[0-9]{1,7})\.x")


@dataclass(frozen=True)
class LtsMark:
    """The start of the support of one minor line."""

    line: tuple[int, int]
    cut: date
    reason: CutReason


def all_releases(repo: Path) -> list[Version]:
    """Every release tag of the repo, lowest first."""
    return tag_versions(git(repo, "tag", "--list", "v*"))


def last_release(repo: Path, ref: str) -> Version | None:
    """The highest release tag that `ref` contains."""
    return max(tag_versions(git(repo, "tag", "--list", "v*", "--merged", ref)), default=None)


def lts_marks(repo: Path) -> list[LtsMark]:
    """Every `lts/X.Y` mark, lowest line first. Raises `ValueError` for a damaged mark."""
    fields = ("refname:strip=2", "objecttype", "taggerdate:unix", "contents")
    layout = "".join(f"%({field})%00" for field in fields)
    parts = git(repo, "for-each-ref", f"--format={layout}", "refs/tags/lts").split("\0")
    marks = [
        _mark(parts[at].strip(), parts[at + 1], parts[at + 2], parts[at + 3])
        for at in range(0, len(parts) - 1, len(fields))
    ]
    return sorted(marks, key=lambda mark: mark.line)


def lts_branches(repo: Path) -> list[str]:
    """The `release/X.Y.x` branches of origin, lowest line first."""
    names = git(repo, "for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin/release")
    lines = {name: branch_line(name) for name in names.splitlines()}
    return sorted(
        (name for name, line in lines.items() if line is not None),
        key=lambda name: lines[name] or (0, 0),
    )


def branch_line(name: str) -> tuple[int, int] | None:
    """The line of an LTS branch name, or `None` for another name."""
    match = _LTS_BRANCH.fullmatch(name)
    return None if match is None else _line(match.group(1))


def _line(text: str) -> tuple[int, int] | None:
    try:
        return Version.parse(f"{text}.0").line
    except ValueError:
        return None


def tag_versions(names: str) -> list[Version]:
    """The release tags in a list of tag names, one per line, lowest first."""
    found = []
    for name in names.splitlines():
        try:
            found.append(Version.parse(name))
        except ValueError:
            continue
    return sorted(found)


def _mark(name: str, kind: str, stamp: str, message: str) -> LtsMark:
    shape = _MARK.fullmatch(name)
    line = None if shape is None else _line(shape.group(1))
    reason = _REASON.search(message)
    if line is None or kind != "tag" or reason is None:
        raise ValueError(
            f"Cannot read the LTS mark {name}: it must be an annotated tag with the name lts/X.Y "
            "and the line `reason: quarter` or `reason: major`. Delete it and make it again"
        )
    cut = datetime.fromtimestamp(int(stamp), UTC).date()
    return LtsMark(line, cut, cast(CutReason, reason.group(1)))
