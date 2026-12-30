import re

import pytest

from continuous_release.config import Config, ConfigError, load_config


def write_config(root, text):
    path = root / ".github" / "continuous-release.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)


def test_defaults(tmp_path):
    write_config(tmp_path, 'ci_workflow = "ci.yml"\n')
    assert load_config(tmp_path) == Config("ci.yml", None, (), None, 6, False)


def test_every_field(tmp_path):
    (tmp_path / "VERSION").write_text("1.0.0\n")
    (tmp_path / "prepare.sh").write_text("true\n")
    write_config(
        tmp_path,
        'ci_workflow = "ci.yml"\npublish_workflow = "publish.yaml"\n'
        'version_files = ["VERSION"]\nprepare = "prepare.sh"\nlts_months = 12\nsummary = true\n',
    )
    want = Config("ci.yml", "publish.yaml", ("VERSION",), "prepare.sh", 12, True)
    assert load_config(tmp_path) == want


@pytest.mark.parametrize(
    ("line", "word"),
    [
        ("lts_months = 0", "lts_months"),
        ("lts_months = true", "lts_months"),
        ("lts_months = 100000", "lts_months"),
        ('version_files = ["../x"]', "version_files"),
        ('version_files = ["/etc/hosts"]', "version_files"),
        ('version_files = "VERSION"', "version_files"),
        ('version_files = ["missing.toml"]', "missing.toml"),
        ('prepare = "missing.sh"', "missing.sh"),
        ('publish_workflow = "dir/publish.yml"', "publish_workflow"),
        ('publish_workflow = "--repo.yml"', "publish_workflow"),
        ('summary = "yes"', "summary"),
        ("sumary = true", "sumary"),
    ],
)
def test_config_error_names_the_field(tmp_path, line, word):
    write_config(tmp_path, f'ci_workflow = "ci.yml"\n{line}\n')
    with pytest.raises(ConfigError, match=re.escape(word)):
        load_config(tmp_path)


def test_link_out_of_the_repo_is_refused(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (tmp_path / "VERSION").write_text("1.0.0\n")
    (root / "VERSION").symlink_to(tmp_path / "VERSION")
    write_config(root, 'ci_workflow = "ci.yml"\nversion_files = ["VERSION"]\n')
    with pytest.raises(ConfigError, match="version_files"):
        load_config(root)


@pytest.mark.parametrize(
    ("text", "word"), [("", "ci_workflow"), ("ci_workflow = ", "TOML"), ("ci_workflow = 1", "ci_w")]
)
def test_bad_file_names_the_problem(tmp_path, text, word):
    write_config(tmp_path, text)
    with pytest.raises(ConfigError, match=word):
        load_config(tmp_path)


def test_missing_file_names_the_path(tmp_path):
    with pytest.raises(ConfigError, match=r"\.github/continuous-release\.toml"):
        load_config(tmp_path)
