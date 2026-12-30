"""Release versions of the form X.Y.Z."""

import re
from dataclasses import dataclass

# Seven digits keep a damaged tag from becoming a huge number.
_SHAPE = re.compile(r"v?([0-9]{1,7})\.([0-9]{1,7})\.([0-9]{1,7})")


@dataclass(frozen=True, order=True)
class Version:
    """A release version, ordered by number."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: str) -> Version:
        """Read `v2.4.1` or `2.4.1`. Raises `ValueError` for any other text."""
        match = _SHAPE.fullmatch(text)
        if match is None or any(len(part) > 1 and part[0] == "0" for part in match.groups()):
            raise ValueError(
                f"Cannot read the version {text!r}: use the form X.Y.Z with no leading zero"
            )
        return cls(*(int(part) for part in match.groups()))

    @property
    def tag(self) -> str:
        """The release tag, such as `v2.4.1`."""
        return f"v{self}"

    @property
    def line(self) -> tuple[int, int]:
        """The minor line, such as `(2, 4)`."""
        return (self.major, self.minor)

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"
