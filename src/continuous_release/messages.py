"""Checks that git-cliff can read a commit message."""

import re

TYPES = (
    *("feat", "fix", "perf", "revert", "build"),
    *("chore", "ci", "docs", "refactor", "style", "test"),
)
_SHAPE = re.compile(r"([a-z]+)(?:\([^()]+\))?!?: \S.*")
# git writes these subjects itself.
_FROM_GIT = ("Merge ", 'Revert "')


def check_message(text: str) -> str | None:
    """The problem of a commit message, or `None` when git-cliff can read it."""
    subject, _, rest = text.partition("\n")
    shape = _SHAPE.fullmatch(subject)
    is_known = shape is not None and shape.group(1) in TYPES
    if not is_known and not subject.startswith(_FROM_GIT):
        return (
            f"The subject {subject!r} is not readable. Write it as `type(scope): subject`, where "
            f"the scope is optional and the type is one of {', '.join(TYPES)}"
        )
    if rest.split("\n", 1)[0].strip():
        return (
            "The body starts on the second line, so the release would leave out the change. "
            "Put an empty line after the `type(scope): subject` line"
        )
    return None
