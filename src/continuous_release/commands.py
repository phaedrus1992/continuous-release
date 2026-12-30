"""Runs an external command and reports its failure with context."""

import os
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

TIMEOUT_SECONDS = 60


class CommandError(RuntimeError):
    """An external command failed, or did not end in time.

    `status` is its exit status, or `None` when it gave none.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def run(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None, text: str | None = None
) -> str:
    """Run `argv` in `cwd` and return its stdout. `env` adds to the environment, `text` is stdin."""
    shown = shlex.join(argv)
    try:
        done = subprocess.run(
            argv,
            cwd=cwd,
            env={**os.environ, **(env or {})},
            input=text or "",
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_SECONDS,
        )
    except FileNotFoundError as error:
        raise CommandError(f"Cannot run `{shown}`: {error}. Install the command") from error
    except subprocess.TimeoutExpired as error:
        raise CommandError(
            f"`{shown}` did not end in {TIMEOUT_SECONDS} seconds. Run it again"
        ) from error
    except subprocess.CalledProcessError as error:
        raise CommandError(
            f"`{shown}` failed with status {error.returncode}: {error.stderr.strip()}",
            error.returncode,
        ) from error
    return done.stdout


def git(repo: Path, *args: str, env: Mapping[str, str] | None = None) -> str:
    """Run one git command in `repo` and return its stdout with no final newline."""
    return run(["git", *args], repo, env).rstrip("\n")
