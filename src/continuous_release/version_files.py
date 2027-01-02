"""Writes a version into the known version files, and runs the `prepare` script."""

import os
import re
import subprocess
import tempfile
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from continuous_release.config import Config
from continuous_release.prepare_user import PrepareUserError, command_prefix
from continuous_release.versions import Version

PREPARE_SECONDS = 600
_FIX = "Remove it from version_files, and change it in a `prepare` script"
# The next triple quote, string of one line, or comment.
_QUOTE = re.compile(r"""(?P<triple>"{3}|'{3})|"(?:\\.|[^"\\])*"|'[^']*'|(?P<comment>#)""")
# The end of a string of more than one line. It can hold two more quotes, and only a basic
# string has escapes.
_CLOSE = {
    '"""': re.compile(r'\\.|(?P<end>"{3,5})'),
    "'''": re.compile(r"(?P<end>'{3,5})"),
}
_HEADER = re.compile(r"\s*(\[\[?)\s*([^\[\]]+?)\s*\]\]?\s*(?:#.*)?")
_VERSION_LINE = re.compile(r"""(\s*version\s*=\s*)(["'])([^"']*)\2""")
_MANIFESTS = {"Cargo.lock": "Cargo.toml", "uv.lock": "pyproject.toml"}


class VersionFileError(Exception):
    """A version file cannot be changed, or the `prepare` script failed."""


def set_version(root: Path, config: Config, new: Version) -> None:
    """Write `new` into each version file of the project at `root`."""
    # A lock file needs the old version of its manifest, so no file is written before all are read.
    changed = {name: _changed(root, name, new) for name in config.version_files}
    for name, text in changed.items():
        (root / name).write_text(text, encoding="utf-8", newline="")


def run_prepare(root: Path, script: str, env: dict[str, str]) -> None:
    """Run the script of the project in `root`, with `env` and without the token of the run."""
    kept = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    # A file holds the output, so a process that the script leaves behind cannot stop the run.
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as output:
        try:
            with command_prefix(root, env, PREPARE_SECONDS) as prefix:
                done = subprocess.run(
                    [*prefix, str((root / script).resolve())],
                    cwd=root,
                    env=kept | env,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    # With a prefix, `timeout` in it ends the script first.
                    timeout=PREPARE_SECONDS + (60 if prefix else 0),
                    check=False,
                )
        except PrepareUserError as error:
            raise VersionFileError(str(error)) from error
        except OSError as error:
            raise VersionFileError(
                f"Cannot run the prepare script {script}: {error.strerror}. "
                "Make it executable, and start it with a `#!` line"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise _too_slow(script) from error
        output.seek(0)
        text = output.read()
    # `timeout` ends with 124, or with 137 when the script did not stop at the first signal.
    if prefix and done.returncode in (124, 137):
        raise _too_slow(script)
    if done.returncode != 0:
        raise VersionFileError(
            f"The prepare script {script} failed with status {done.returncode}. "
            f"Correct it. Its output:\n{text.strip()}"
        )
    print(text, end="")


def _too_slow(script: str) -> VersionFileError:
    return VersionFileError(
        f"The prepare script {script} did not end in {PREPARE_SECONDS} seconds. Make it faster"
    )


def _changed(root: Path, name: str, new: Version) -> str:
    kind = Path(name).name
    text = _read(root, name, name)
    if kind == "VERSION":
        return _version_text(text, name, new)
    if kind in _MANIFESTS:
        return _changed_lock(root, name, text, new)
    if kind not in _MANIFESTS.values():
        raise VersionFileError(f"Cannot write a version into {name}: the file is not known. {_FIX}")
    want = _parse(text, name)
    path = _version_table(want, name)
    _table(want, path)["version"] = str(new)
    changed = _replace(text, lambda header, _: header == ("[", ".".join(path)), new)
    return _checked(changed, name, want)


def _changed_lock(root: Path, name: str, text: str, new: Version) -> str:
    manifest = str(Path(name).with_name(_MANIFESTS[Path(name).name]))
    data = _parse(_read(root, manifest, name), manifest)
    old = _table(data, _version_table(data, manifest))["version"]
    want = _parse(text, name)
    packages = want.get("package", [])
    local = {at for at, item in enumerate(packages) if _is_local(item) and item["version"] == old}
    if not local:
        raise VersionFileError(
            f"Cannot write a version into {name}: no local package has the version {old} "
            f"of {manifest}. {_FIX}"
        )
    for at in local:
        packages[at]["version"] = str(new)
    changed = _replace(text, lambda head, at: head == ("[[", "package") and at in local, new)
    return _checked(changed, name, want)


def _is_local(package: dict[str, Any]) -> bool:
    source = package.get("source", {"editable": "."})
    return (
        "version" in package
        and isinstance(source, dict)
        and not source.keys().isdisjoint({"editable", "virtual"})
    )


def _version_text(text: str, name: str, new: Version) -> str:
    try:
        old = Version.parse(text.strip())
    except ValueError as error:
        raise VersionFileError(f"Cannot write a version into {name}: {error}. {_FIX}") from error
    return text.replace(str(old), str(new))


def _version_table(data: dict[str, Any], name: str) -> tuple[str, ...]:
    known = {
        "Cargo.toml": [("package",), ("workspace", "package")],
        "pyproject.toml": [("project",)],
    }
    for table in known[Path(name).name]:
        found: Any = data
        for key in (*table, "version"):
            found = found.get(key) if isinstance(found, dict) else None
        if isinstance(found, str):
            return table
    raise VersionFileError(f"Cannot write a version into {name}: it holds no version. {_FIX}")


def _table(data: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    for key in path:
        data = data[key]
    return data


def _replace(text: str, wanted: Callable[[tuple[str, str], int], bool], new: Version) -> str:
    """Change the version line of each wanted table, and leave every other character.

    `wanted` gets the brackets and the name of a table, and the index of the last `[[package]]`.
    """
    lines = text.splitlines(keepends=True)
    active, package = False, -1
    quotes = None
    for at, line in enumerate(lines):
        if quotes is not None:
            if (end := _close(line, quotes, 0)) is not None:
                quotes = _opened(line[end:])
            continue
        # A string of more than one line can hold text that looks like a table or a key.
        quotes = _opened(line)
        header = _HEADER.fullmatch(line.rstrip())
        if header is not None:
            head = (header.group(1), header.group(2))
            package += head == ("[[", "package")
            active = wanted(head, package)
        elif active and (found := _VERSION_LINE.match(line)):
            lines[at] = f"{found.group(1)}{found.group(2)}{new}{line[found.end() - 1 :]}"
    return "".join(lines)


def _opened(line: str) -> str | None:
    """The triple quote that is still open at the end of `line`, or `None`."""
    at = 0
    while (found := _QUOTE.search(line, at)) is not None:
        mark = found.group("triple")
        if mark is None:
            if found.group("comment"):
                return None
            at = found.end()
            continue
        end = _close(line, mark, found.end())
        if end is None:
            return mark
        at = end
    return None


def _close(line: str, mark: str, at: int) -> int | None:
    """The position after the quotes that end the string of `mark`, or `None`."""
    ends = (found.end() for found in _CLOSE[mark].finditer(line, at) if found["end"])
    return next(ends, None)


def _checked(changed: str, name: str, want: dict[str, Any]) -> str:
    # The line scan does not know every TOML form, so the parsed result decides.
    if _parse(changed, name) != want:
        raise VersionFileError(
            f"Cannot write a version into {name}: the layout is not known. {_FIX}"
        )
    return changed


def _read(root: Path, path: str, name: str) -> str:
    try:
        return (root / path).read_text(encoding="utf-8", newline="")
    except FileNotFoundError as error:
        raise VersionFileError(
            f"Cannot write a version into {name}: {path} does not exist on this branch. {_FIX}"
        ) from error


def _parse(text: str, name: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise VersionFileError(
            f"Cannot read {name}: it is not valid TOML: {error}. {_FIX}"
        ) from error
