"""Inserts and extracts one version section of `CHANGELOG.md`."""

import re
from datetime import date

from continuous_release.versions import Version

_SECTION = re.compile(r"^## ", re.MULTILINE)
_UNRELEASED = re.compile(r"## \[?unreleased\b", re.IGNORECASE)


def insert(text: str, version: Version, day: date, changes: str) -> str:
    """Add the section of `version` above the older ones, or replace the section it has."""
    text = text or "# Changelog\n"
    found = _find(text, version)
    if found is None:
        start = end = _first_release(text)
    else:
        start, end = found.start(), _end(text, found)
    body = changes.strip()
    section = f"## [{version}] - {day.isoformat()}\n" + (f"\n{body}\n" if body else "")
    before = text[:start].rstrip("\n")
    after = text[end:]
    return f"{before}\n\n{section}" + (f"\n{after}" if after else "")


def remove(text: str, version: Version) -> str:
    """The text without the section of `version`. A text with no such section stays the same."""
    found = _find(text, version)
    if found is None:
        return text
    return text[: found.start()] + text[_end(text, found) :]


def extract(text: str, version: Version) -> str:
    """The body of the section of `version`. Raises `KeyError` when no section has it."""
    found = _find(text, version)
    if found is None:
        raise KeyError(f"CHANGELOG.md has no section for {version}")
    return text[found.end() : _end(text, found)].strip()


def _find(text: str, version: Version) -> re.Match[str] | None:
    number = re.escape(str(version))
    return re.search(rf"^## \[?v?{number}\]?(?=[ \t\r(]|$)[^\n]*", text, re.MULTILINE)


def _end(text: str, heading: re.Match[str]) -> int:
    following = _SECTION.search(text, heading.end())
    return len(text) if following is None else following.start()


def _first_release(text: str) -> int:
    for heading in _SECTION.finditer(text):
        if _UNRELEASED.match(text, heading.start()) is None:
            return heading.start()
    return len(text)
