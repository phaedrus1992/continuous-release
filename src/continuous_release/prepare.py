"""Builds the files of a version commit.

The script runs in a job with no app token, because the project, or a tool that it uses, writes
the script. That job builds the whole version commit, and sends it to the release job as a patch
against the branch head. The release job applies the patch, and never runs the script.
"""

import json
import tempfile
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from continuous_release import remote
from continuous_release.changelog import extract, insert, remove
from continuous_release.cliff import change_list
from continuous_release.commands import CommandError, git
from continuous_release.config import Config
from continuous_release.plan import BranchPlan
from continuous_release.version_files import run_prepare, set_version
from continuous_release.versions import Version

CHANGELOG = "CHANGELOG.md"
_PATCH = "prepare.patch"
_META = "prepare.json"


class PrepareError(Exception):
    """The changes of the `prepare` script cannot be made or used."""


@contextmanager
def worktree(repo: Path, commit: str) -> Generator[Path]:
    """Yield a clean checkout of `commit` that is removed after use."""
    with tempfile.TemporaryDirectory(prefix="continuous-release-") as folder:
        root = Path(folder) / "tree"
        git(repo, "worktree", "add", "--quiet", "--detach", str(root), commit, env=remote.git_env())
        try:
            yield root
        finally:
            git(repo, "worktree", "remove", "--force", str(root))


def write_version_files(
    root: Path, config: Config, version: Version, changes: str, dropped: Sequence[Version] = ()
) -> None:
    """Write the changelog section and the version files. `dropped` sections are removed."""
    drop_sections(root, dropped)
    path = root / CHANGELOG
    text = path.read_text(encoding="utf-8", newline="") if path.exists() else ""
    text = insert(text, version, datetime.now(UTC).date(), changes)
    path.write_text(text, encoding="utf-8", newline="")
    set_version(root, config, version)


def drop_sections(root: Path, dropped: Sequence[Version]) -> None:
    """Remove from the changelog the sections of versions that got no release."""
    path = root / CHANGELOG
    if not dropped or not path.exists():
        return
    text = path.read_text(encoding="utf-8", newline="")
    for version in dropped:
        text = remove(text, version)
    path.write_text(text, encoding="utf-8", newline="")


def check_section(root: Path, version: Version) -> None:
    """Refuse a changelog that the `prepare` script left without the section of `version`."""
    try:
        extract((root / CHANGELOG).read_text(encoding="utf-8"), version)
    except (KeyError, OSError) as error:
        raise PrepareError(
            f"Cannot release {version}: {CHANGELOG} has no section `## [{version}]` after the "
            "prepare script. Correct the script, so that it keeps that section"
        ) from error


def write_patch(repo: Path, config: Config, plan: BranchPlan, out: Path) -> str | None:
    """Build the version commit with the `prepare` script, and write it to `out` as a patch.

    Returns the reason when it writes nothing.
    """
    version = plan.version
    if config.prepare is None:
        return "the project has no prepare script"
    if version is None or plan.refused:
        return plan.refused or "the plan releases no version"
    head = plan.head or remote.branch_commit(repo, plan.branch)
    if head is None:
        raise PrepareError(
            f"Cannot prepare {version}: origin has no branch {plan.branch}. Start a new run"
        )
    with worktree(repo, head) as root:
        write_version_files(root, config, version, change_list(repo, head, version))
        old = "" if plan.last is None else str(plan.last)
        run_prepare(root, config.prepare, {"NEW_VERSION": str(version), "OLD_VERSION": old})
        check_section(root, version)
        git(root, "add", "--all")
        out.mkdir(parents=True, exist_ok=True)
        save_patch(root, head, out / _PATCH)
    meta = {"head": head, "version": str(version)}
    (out / _META).write_text(json.dumps(meta), encoding="utf-8")
    return None


def save_patch(root: Path, base: str, patch: Path) -> None:
    """Write the staged changes of `root` since `base` to the file `patch`."""
    # Each option keeps a git setting of the runner from changing the form of the patch.
    git(
        root,
        *("diff", "--cached", "--binary", "--no-renames", "--no-ext-diff", "--no-textconv"),
        *("--src-prefix=a/", "--dst-prefix=b/", f"--output={patch.resolve()}", base),
    )


def load_patch(root: Path, patch: Path) -> None:
    """Apply the file `patch` to the worktree and the index of `root`."""
    # `--index` also takes a file that `.gitignore` names. `git apply` refuses a path outside
    # the tree or in `.git`.
    git(root, "apply", "--index", "--whitespace=nowarn", str(patch.resolve()))


def apply_patch(root: Path, prepared: Path | None, head: str, version: Version) -> None:
    """Apply the patch of the prepare job to `root`, which is a clean checkout of `head`."""
    folder, meta = _read_meta(prepared, version)
    if meta.get("head") != head or meta.get("version") != str(version):
        raise PrepareError(
            f"Cannot release {version}: the patch of the prepare job is for {meta.get('version')} "
            f"at {meta.get('head')}, and this release is for {head}. The branch or its plan "
            "changed between the two jobs. Start a new run. A re-run of the failed jobs uses the "
            "same patch"
        )
    patch = folder / _PATCH
    if not patch.is_file():
        raise PrepareError(
            f"Cannot release {version}: {_PATCH} is missing from the patch of the prepare job. "
            "Start a new run"
        )
    # The branch can hold the files already, after a version that got no release.
    if not patch.stat().st_size:
        return
    try:
        load_patch(root, patch)
    except CommandError as error:
        raise PrepareError(
            f"Cannot release {version}: the patch of the prepare job does not apply to {head}. "
            f"Start a new run. {error}"
        ) from error


def _read_meta(prepared: Path | None, version: Version) -> tuple[Path, dict[str, object]]:
    problem = "this run has no patch from `cr prepare`"
    if prepared is not None and (prepared / _META).is_file():
        try:
            meta = json.loads((prepared / _META).read_text(encoding="utf-8"))
        except ValueError as error:
            meta, problem = None, f"its patch cannot be read ({error})"
        if isinstance(meta, dict):
            return prepared, meta
    raise PrepareError(
        f"Cannot release {version}: the project has a prepare script, and {problem}. Look at the "
        "prepare job of this run. When it passed, the branch or its plan changed after it: start "
        "a new run"
    )
