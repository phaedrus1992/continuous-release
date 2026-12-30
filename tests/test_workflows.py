"""Checks the parts of the workflows that no linter reads."""

import re
import tomllib
from pathlib import Path

import yaml

from continuous_release.cli import WAITS
from continuous_release.config import load_config

ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def load(name):
    # YAML 1.1 reads the key `on` as true.
    return yaml.safe_load((WORKFLOWS / name).read_text().replace("\non:", "\n'on':", 1))


def steps(job):
    return load("release.yml")["jobs"][job]["steps"]


def test_each_phase_gets_a_new_app_token_and_each_wait_gets_none():
    order = []
    for step in steps("release"):
        command = re.search(
            r"cr\" (release .*--phase (\w+)|wait .*--for (\w+))", step.get("run", ""), re.DOTALL
        )
        if command is None:
            if "create-github-app-token" in step.get("uses", ""):
                order.append("token")
            continue
        token = step["env"]["GH_TOKEN"]
        if command.group(2):
            assert token == f"${{{{ steps.{command.group(2)}-token.outputs.token }}}}"
            order.append(command.group(2))
        else:
            assert token == "${{ github.token }}"
            order.append(f"wait {command.group(3)}")
    assert order == [
        *("wait ci", "token", "propose"),
        *("wait ci", "token", "land"),
        *("wait publish", "token", "publish"),
    ]


def test_every_job_ends_with_an_alert_that_needs_no_app_token():
    for job in ("plan", "release"):
        last = steps(job)[-1]
        assert "failure()" in last["if"]
        assert last["env"]["GH_TOKEN"] == "${{ github.token }}"
        assert 'cr" alert' in last["run"]


def test_the_waits_end_before_the_job_does():
    waits = 2 * WAITS.ci_minutes + WAITS.publish_minutes
    assert waits + WAITS.merge_minutes < load("release.yml")["jobs"]["release"]["timeout-minutes"]


def test_no_script_holds_an_expression():
    files = [*WORKFLOWS.glob("*.yml"), *ROOT.glob("actions/*/action.yml")]
    assert len(files) == 5
    for path in files:
        data = yaml.safe_load(path.read_text())
        jobs = data.get("jobs", {"action": data.get("runs", {})})
        for job in jobs.values():
            for step in job.get("steps", []):
                assert "${{" not in step.get("run", ""), path


def test_readme_holds_the_caller_workflow_of_this_repo():
    readme = (ROOT / "README.md").read_text()
    block = next(
        text for text in re.findall(r"```yaml\n(.*?)```", readme, re.DOTALL) if "schedule:" in text
    )
    own = load("weekly.yml")
    shown = yaml.safe_load(block.replace("\non:", "\n'on':", 1))
    assert shown["on"] == own["on"]
    ours, theirs = own["jobs"]["release"], shown["jobs"]["release"]
    for key in ("permissions", "with", "secrets"):
        assert theirs[key] == ours[key]
    assert theirs["uses"].split("@")[0].endswith(ours["uses"].removeprefix("$/"))


def test_configuration_of_this_repo_is_valid():
    config = load_config(ROOT)
    assert (WORKFLOWS / config.ci_workflow).is_file()
    assert "pyproject.toml" in config.version_files


def test_readme_names_each_configuration_key():
    readme = (ROOT / "README.md").read_text()
    for key in (
        "ci_workflow",
        "publish_workflow",
        "version_files",
        "prepare",
        "lts_months",
        "summary",
    ):
        assert f"| `{key}` |" in readme


def test_tools_have_one_version_of_uv():
    text = "".join(
        path.read_text() for path in [*WORKFLOWS.glob("*.yml"), *ROOT.glob("actions/*/*.yml")]
    )
    versions = set(re.findall(r"version: (0\.[0-9.]+)", text))
    build = tomllib.loads((ROOT / "pyproject.toml").read_text())["build-system"]["requires"][0]
    assert len(versions) == 1
    assert versions.pop() in build
