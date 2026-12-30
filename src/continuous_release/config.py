"""The project configuration in `.github/continuous-release.toml`."""

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

CONFIG_PATH = ".github/continuous-release.toml"
_WORKFLOW = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.ya?ml")
_MAX_MONTHS = 120
_REQUIRED = object()


class ConfigError(Exception):
    """The project configuration is missing or not valid."""


@dataclass(frozen=True)
class Config:
    """The settings of one project."""

    ci_workflow: str
    publish_workflow: str | None
    version_files: tuple[str, ...]
    prepare: str | None
    lts_months: int
    summary: bool


def load_config(root: Path) -> Config:
    """Read and check the configuration of the project at `root`."""
    data = _read(root / CONFIG_PATH)
    _refuse_unknown_keys(data)
    workflow = "the file name of a workflow"
    months = f"a whole number from 1 to {_MAX_MONTHS}"
    version_files = _field(data, "version_files", _is_path_list, "a list of paths", [])
    prepare = _field(data, "prepare", _is_path, "a path", None)
    for name in version_files:
        _check_file(root, "version_files", name)
    if prepare is not None:
        _check_file(root, "prepare", prepare)
    return Config(
        ci_workflow=_field(data, "ci_workflow", _is_workflow, workflow),
        publish_workflow=_field(data, "publish_workflow", _is_workflow, workflow, None),
        version_files=tuple(version_files),
        prepare=prepare,
        lts_months=_field(data, "lts_months", _is_months, months, 6),
        summary=_field(data, "summary", _is_bool, "true or false", False),
    )


def _read(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(
            f"Cannot read {CONFIG_PATH}: the file does not exist. Create it and set ci_workflow"
        ) from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"Cannot read {CONFIG_PATH}: it is not valid TOML: {error}") from error


def _refuse_unknown_keys(data: dict[str, Any]) -> None:
    known = [field.name for field in fields(Config)]
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise ConfigError(
            f"Cannot read {CONFIG_PATH}: unknown key {', '.join(unknown)}. Use {', '.join(known)}"
        )


def _field(
    data: dict[str, Any],
    name: str,
    accepts: Callable[[Any], bool],
    want: str,
    default: Any = _REQUIRED,
) -> Any:
    if name not in data:
        if default is _REQUIRED:
            raise ConfigError(f"Cannot read {CONFIG_PATH}: {name} is missing. Set it to {want}")
        return default
    if not accepts(data[name]):
        raise ConfigError(
            f"Cannot read {CONFIG_PATH}: {name} must be {want}, got {data[name]!r}. Correct it"
        )
    return data[name]


def _is_workflow(value: Any) -> bool:
    return isinstance(value, str) and _WORKFLOW.fullmatch(value) is not None


def _is_months(value: Any) -> bool:
    return type(value) is int and 1 <= value <= _MAX_MONTHS


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_path(value: Any) -> bool:
    return isinstance(value, str) and value != "" and "\0" not in value


def _is_path_list(value: Any) -> bool:
    return isinstance(value, list) and all(_is_path(item) for item in value)


def _check_file(root: Path, field: str, name: str) -> None:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ConfigError(
            f"Cannot read {CONFIG_PATH}: {field} has the path {name!r}, which is outside the "
            "repo. Use a path inside it"
        )
    if not path.is_file():
        raise ConfigError(
            f"Cannot read {CONFIG_PATH}: {field} names {name!r}, and that file does not exist. "
            "Create it or remove the name"
        )
