"""Runs the `prepare` script as a second user, which cannot read the token of the run.

`CR_PREPARE_USER` names that user. It needs `sudo` with no password, as a GitHub runner has.
"""

import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")


class PrepareUserError(Exception):
    """The second user cannot be used."""


@contextmanager
def command_prefix(root: Path, env: dict[str, str], seconds: int) -> Generator[list[str]]:
    """Yield the words to put before the script in `root`. With no second user, there are none."""
    user = os.environ.get("CR_PREPARE_USER", "")
    if not user:
        yield []
        return
    if _NAME.fullmatch(user) is None:
        raise PrepareUserError(
            f"CR_PREPARE_USER is not a user name: {user!r}. Use a to z, digits, and `-`"
        )
    _open_to_others(root)
    with tempfile.TemporaryDirectory(prefix="continuous-release-home-") as home:
        Path(home).chmod(0o777)
        pairs = {"PATH": os.environ["PATH"], "HOME": home} | env | _trust(root)
        try:
            # `timeout` runs as the second user, because this process cannot signal `sudo`.
            yield [
                *("sudo", "-n", "-u", user, "env", "-i"),
                *(f"{name}={value}" for name, value in pairs.items()),
                *("timeout", "--kill-after=10", str(seconds)),
            ]
        finally:
            _take_back(user, [str(root), home])


def _trust(root: Path) -> dict[str, str]:
    """Let `git` of the second user read the worktree that another user owns."""
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": str(root),
    }


def _open_to_others(root: Path) -> None:
    """Let each user write the files of the worktree, and not its `.git` file."""
    root.parent.chmod(stat.S_IMODE(root.parent.stat().st_mode) | 0o011)
    for folder, names, files in root.walk():
        for path in (folder / name for name in [*names, *files]):
            if path == root / ".git" or path.is_symlink():
                continue
            mode = stat.S_IMODE(path.stat().st_mode)
            run = 0o001 if path.is_dir() or mode & 0o111 else 0
            path.chmod(mode | 0o006 | run)
    # The sticky bit stops another user from renaming or removing `.git`.
    root.chmod(stat.S_IMODE(root.stat().st_mode) | 0o007 | stat.S_ISVTX)


def _take_back(user: str, folders: list[str]) -> None:
    """End each process of the user, then own its files again, so that they can be removed."""
    # `pkill` ends with status 1 when there is no process to end.
    _sudo(["pkill", "-KILL", "-u", user], allowed=(0, 1))
    _sudo(["chown", "-R", "-h", f"{os.getuid()}:{os.getgid()}", *folders], allowed=(0,))


def _sudo(command: list[str], *, allowed: tuple[int, ...]) -> None:
    done = subprocess.run(
        ["sudo", "-n", *command], capture_output=True, encoding="utf-8", check=False
    )
    if done.returncode not in allowed:
        raise PrepareUserError(
            f"`sudo {command[0]}` failed with status {done.returncode} after the prepare script: "
            f"{done.stderr.strip()}"
        )
