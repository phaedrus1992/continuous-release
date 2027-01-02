import tomllib

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from continuous_release.config import Config
from continuous_release.version_files import VersionFileError, run_prepare, set_version
from continuous_release.versions import Version

NEW = Version(2, 5, 0)

CARGO_WORKSPACE = """# The workspace.
[workspace]
members = ["a"]

[workspace.package]
edition = "2024"
version = "2.4.1"   # keep in step

[workspace.dependencies]
serde = { version = "2.4.1" }

[workspace.dependencies.other]
version = "2.4.1"
"""

CARGO_LOCK = """version = 4

[[package]]
name = "a"
version = "2.4.1"
dependencies = ["serde"]

[[package]]
name = "own-version"
version = "0.7.0"

[[package]]
name = "serde"
version = "2.4.1"
source = "registry+https://github.com/rust-lang/crates.io-index"
"""

UV_LOCK = """version = 1

[[package]]
name = "tool"
version = "2.4.1"
source = { editable = "." }

[package.metadata]
requires-dist = [{ name = "serde", specifier = "==2.4.1" }]

[[package]]
name = "serde"
version = "2.4.1"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "near"
version = "2.4.1"
source = { directory = "../near" }
"""


def config(*names):
    return Config("ci.yml", None, names, None, 6, False)


def script(path, *lines):
    path.write_text("\n".join(["#!/bin/sh", *lines]) + "\n")
    path.chmod(0o755)


def test_cargo_workspace_keeps_comments_and_dependency_versions(tmp_path):
    (tmp_path / "Cargo.toml").write_text(CARGO_WORKSPACE)
    set_version(tmp_path, config("Cargo.toml"), NEW)
    want = CARGO_WORKSPACE.replace('version = "2.4.1"   #', 'version = "2.5.0"   #')
    assert (tmp_path / "Cargo.toml").read_text() == want


def test_cargo_package_version(tmp_path):
    text = '[package]\nname = "a"\nversion = "2.4.1"\n\n[dependencies]\nb = "2.4.1"\n'
    (tmp_path / "Cargo.toml").write_text(text)
    set_version(tmp_path, config("Cargo.toml"), NEW)
    assert (tmp_path / "Cargo.toml").read_text() == text.replace("2.4.1", "2.5.0", 1)


def test_cargo_lock_changes_only_local_packages(tmp_path):
    (tmp_path / "Cargo.toml").write_text(CARGO_WORKSPACE)
    (tmp_path / "Cargo.lock").write_text(CARGO_LOCK)
    set_version(tmp_path, config("Cargo.toml", "Cargo.lock"), NEW)
    want = CARGO_LOCK.replace("2.4.1", "2.5.0", 1)
    assert (tmp_path / "Cargo.lock").read_text() == want


@pytest.mark.parametrize("names", [("pyproject.toml", "uv.lock"), ("uv.lock", "pyproject.toml")])
def test_uv_project_in_any_order(tmp_path, names):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'tool'\nversion = '2.4.1'\n")
    (tmp_path / "uv.lock").write_text(UV_LOCK)
    set_version(tmp_path, config(*names), NEW)
    assert (tmp_path / "pyproject.toml").read_text().endswith("version = '2.5.0'\n")
    assert (tmp_path / "uv.lock").read_text() == UV_LOCK.replace("2.4.1", "2.5.0", 1)


def test_windows_line_ends_stay(tmp_path):
    (tmp_path / "pyproject.toml").write_bytes(b'[project]\r\nversion = "2.4.1"\r\n')
    set_version(tmp_path, config("pyproject.toml"), NEW)
    assert (tmp_path / "pyproject.toml").read_bytes() == b'[project]\r\nversion = "2.5.0"\r\n'


def test_same_version_changes_nothing(tmp_path):
    (tmp_path / "VERSION").write_text("2.5.0\n")
    set_version(tmp_path, config("VERSION"), NEW)
    assert (tmp_path / "VERSION").read_text() == "2.5.0\n"


@pytest.mark.parametrize(("before", "after"), [("2.4.1\n", "2.5.0\n"), ("v2.4.1", "v2.5.0")])
def test_version_file(tmp_path, before, after):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "VERSION").write_text(before)
    set_version(tmp_path, config("sub/VERSION"), NEW)
    assert (tmp_path / "sub" / "VERSION").read_text() == after


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("package.json", "{}"),
        ("VERSION", "soon\n"),
        ("pyproject.toml", '[project]\ndynamic = ["version"]\n'),
        ("pyproject.toml", 'project = { name = "a", version = "2.4.1" }\n'),
        ("pyproject.toml", 'project = "a"\n'),
        ("pyproject.toml", '[project]\n"version" = "2.4.1"\n'),
        ("pyproject.toml", "[project\n"),
        ("Cargo.toml", "[package]\nversion.workspace = true\n"),
        ("Cargo.lock", CARGO_LOCK),
    ],
)
def test_file_that_cr_cannot_change_points_to_prepare(tmp_path, name, text):
    (tmp_path / name).write_text(text)
    with pytest.raises(VersionFileError, match=f"{name}.*prepare"):
        set_version(tmp_path, config(name), NEW)
    assert (tmp_path / name).read_text() == text


def test_lock_with_no_local_package_points_to_prepare(tmp_path):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "z"\nversion = "9.9.9"\n')
    (tmp_path / "Cargo.lock").write_text(CARGO_LOCK)
    with pytest.raises(VersionFileError, match=r"Cargo\.lock.*prepare"):
        set_version(tmp_path, config("Cargo.lock"), NEW)


def test_file_that_the_branch_does_not_have(tmp_path):
    with pytest.raises(VersionFileError, match=r"VERSION.*does not exist"):
        set_version(tmp_path, config("VERSION"), NEW)


@given(st.builds(Version, *[st.integers(0, 9_999_999)] * 3))
def test_any_version_is_read_back(tmp_path_factory, version):
    root = tmp_path_factory.mktemp("any")
    (root / "Cargo.toml").write_text(CARGO_WORKSPACE)
    set_version(root, config("Cargo.toml"), version)
    data = tomllib.loads((root / "Cargo.toml").read_text())
    assert data["workspace"]["package"]["version"] == str(version)


LINES = [
    'x = """\nversion = "0.0.1"\n[project]\n"""',
    "y = '''\n[tool.a]\nversion = '0.0.1'\n'''",
    'z = """one line"""',
    "# version = '0.0.1'",
    'versions = "0.0.1"',
    "w = ['a', '[b]']",
    "i = \"it'''s\"",
    'j = \'say """\'',
]
OTHERS = [
    '[tool.a]\nversion = "2.4.1"',
    "[[tool.b]]\nversion = '0.0.1'",
    "[tool.c.package]\nversion = '1'",
]


@given(
    st.sampled_from([("pyproject.toml", "project"), ("Cargo.toml", "workspace.package")]),
    st.permutations([*LINES, 'version = "2.4.1" # own']),
    st.permutations(OTHERS),
    st.integers(0, 3),
)
def test_only_the_version_changes_in_any_layout(tmp_path_factory, kind, lines, others, at):
    (name, table), root = kind, tmp_path_factory.mktemp("layout")
    own = "\n".join([f"[{table}]", *lines])
    text = "\n".join([*others[:at], own, *others[at:]]) + "\n"
    (root / name).write_text(text)
    set_version(root, config(name), NEW)
    want = text.replace('version = "2.4.1" # own', 'version = "2.5.0" # own')
    assert (root / name).read_text() == want


def test_prepare_shows_its_output(tmp_path, capfd):
    script(tmp_path / "p.sh", "echo on-stderr >&2")
    run_prepare(tmp_path, "p.sh", {})
    assert "on-stderr" in capfd.readouterr().out


def test_prepare_gets_no_token(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret-value")
    script(tmp_path / "p.sh", "env > seen.txt")
    run_prepare(tmp_path, "p.sh", {"NEW_VERSION": "2.5.0"})
    seen = (tmp_path / "seen.txt").read_text()
    assert "secret-value" not in seen
    assert "NEW_VERSION=2.5.0" in seen


def test_prepare_that_fails_shows_its_output(tmp_path):
    script(tmp_path / "p.sh", "echo on-stdout", "echo on-stderr >&2", "exit 3")
    with pytest.raises(VersionFileError, match=r"(?s)p\.sh.*status 3.*on-stdout.*on-stderr"):
        run_prepare(tmp_path, "p.sh", {})


def test_prepare_that_is_not_executable_names_the_fix(tmp_path):
    (tmp_path / "p.sh").write_text("#!/bin/sh\n")
    with pytest.raises(VersionFileError, match=r"p\.sh.*executable"):
        run_prepare(tmp_path, "p.sh", {})


@pytest.mark.parametrize(
    "line", ["description = \"it'''s\"", 'description = \'say """\'', "d = \"a \\\" ''' b\""]
)
def test_quotes_inside_a_one_line_string_do_not_hide_the_version(tmp_path, line):
    text = f'[project]\n{line}\nversion = "2.4.1"\n'
    (tmp_path / "pyproject.toml").write_text(text)
    set_version(tmp_path, config("pyproject.toml"), NEW)
    assert (tmp_path / "pyproject.toml").read_text() == text.replace("2.4.1", "2.5.0")


QUOTE_MARKS = ['"', "'", '"""', "'''"]
BODIES = st.text(alphabet="\"'#\\= a\n", max_size=10)


@given(st.sampled_from(QUOTE_MARKS), BODIES)
@example('"""', 'a \\""" b')
@example('"""', '"#')
def test_no_string_hides_the_version(tmp_path_factory, mark, body):
    text = f'[project]\nk = {mark}{body}{mark}\nversion = "2.4.1"\n'
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        assume(False)
    assume(data["project"]["version"] == "2.4.1")
    root = tmp_path_factory.mktemp("strings")
    (root / "pyproject.toml").write_text(text)
    set_version(root, config("pyproject.toml"), NEW)
    assert tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"] == str(NEW)
