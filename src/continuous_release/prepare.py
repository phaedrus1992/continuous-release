"""Builds the files of a version commit, and carries the changes of the `prepare` script.

The script runs in a job with no app token, because the project, or a tool that it uses, writes
the script. That job sends the changes to the release job as a patch. The release job applies the
patch, and never runs the script.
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
from continuous_release.commands import git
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
    path = root / CHANGELOG
    text = path.read_text(encoding="utf-8", newline="") if path.exists() else ""
    for old in dropped:
        text = remove(text, old)
    text = insert(text, version, datetime.now(UTC).date(), changes)
    path.write_text(text, encoding="utf-8", newline="")
    set_version(root, config, version)


def write_patch(repo: Path, config: Config, plan: BranchPlan, out: Path) -> None:
    """Run the `prepare` script for the planned version, and write its changes to `out`.

    Writes nothing when the project has no script, or the run releases no version.
    """
    version = plan.version
    if config.prepare is None or version is None or plan.refused:
        return
    head = plan.head or git(repo, "rev-parse", f"refs/remotes/origin/{plan.branch}")
    with worktree(repo, head) as root:
        write_version_files(root, config, version, change_list(repo, head, version))
        git(root, "add", "--all")
        before = git(root, "write-tree")
        old = "" if plan.last is None else str(plan.last)
        run_prepare(root, config.prepare, {"NEW_VERSION": str(version), "OLD_VERSION": old})
        _check_section(root / CHANGELOG, version)
        git(root, "add", "--all")
        out.mkdir(parents=True, exist_ok=True)
        # Each option keeps a git setting of the runner from changing the form of the patch.
        git(
            root,
            *("diff", "--cached", "--binary", "--no-renames", "--no-ext-diff", "--no-textconv"),
            *("--src-prefix=a/", "--dst-prefix=b/", f"--output={(out / _PATCH).resolve()}", before),
        )
    meta = {"head": head, "version": str(version)}
    (out / _META).write_text(json.dumps(meta), encoding="utf-8")


def apply_patch(root: Path, prepared: Path | None, head: str, version: Version) -> None:
    """Apply the changes of the script to `root`, which holds the version files for `head`."""
    if prepared is None or not (prepared / _META).is_file():
        raise PrepareError(
            f"Cannot release {version}: the project has a prepare script, and this run has no "
            "patch from `cr prepare`. Look at the prepare job of this run"
        )
    meta = json.loads((prepared / _META).read_text(encoding="utf-8"))
    if meta != {"head": head, "version": str(version)}:
        raise PrepareError(
            f"Cannot release {version}: the patch of the prepare job is for {meta.get('version')} "
            f"at {meta.get('head')}, and the release is for {head}. The branch moved between the "
            "two jobs. Run the workflow again"
        )
    patch = prepared / _PATCH
    # `git apply` refuses an empty patch, and also a path outside the tree or in `.git`.
    if patch.stat().st_size:
        git(root, "apply", "--whitespace=nowarn", str(patch.resolve()))
    _check_section(root / CHANGELOG, version)


def _check_section(path: Path, version: Version) -> None:
    try:
        extract(path.read_text(encoding="utf-8"), version)
    except (KeyError, OSError) as error:
        raise PrepareError(
            f"Cannot release {version}: {CHANGELOG} has no section `## [{version}]` after the "
            "prepare script. Correct the script, so that it keeps that section"
        ) from error
