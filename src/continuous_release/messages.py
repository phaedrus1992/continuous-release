"""Checks that git-cliff can read a commit message."""

import re

TYPES = (
    "feat",
    "fix",
    "perf",
    "revert",
    "build",
    "chore",
    "ci",
    "docs",
    "refactor",
    "style",
    "test",
)
_SHAPE = re.compile(r"([a-z]+)(?:\([^()]+\))?!?: \S.*")
# git writes these subjects itself.
_MERGE = "Merge "
_REVERT = 'Revert "'
_REAPPLY = re.compile(r'Reapply "(.*)"')


def check_message(text: str, is_merge: bool = True) -> str | None:
    """The problem of a commit message, or `None` when git-cliff can read it.

    With `is_merge` false, the commit has one parent, so a merge subject is a problem.
    """
    subject, _, rest = text.partition("\n")
    again = _REAPPLY.fullmatch(subject)
    # The change list shows the subject in the quotes.
    shape = _SHAPE.fullmatch(again.group(1) if again else subject)
    is_known = shape is not None and shape.group(1) in TYPES
    is_from_git = subject.startswith(_REVERT) or (is_merge and subject.startswith(_MERGE))
    if not is_known and not is_from_git:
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
