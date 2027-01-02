"""Checks the parts of the workflows that no linter reads."""

import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from continuous_release.cli import WAITS
from continuous_release.config import load_config
from continuous_release.report import alert_markdown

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
        *("wait head", "token", "propose"),
        *("wait ci", "token", "land"),
        *("wait publish", "token", "publish"),
    ]


def test_the_job_that_runs_the_prepare_script_holds_no_token():
    job = load("release.yml")["jobs"]["prepare"]
    assert job["permissions"] == {"contents": "read"}
    assert "environment" not in job
    text = yaml.safe_dump(job)
    for word in ("secrets.", "github.token", "GH_TOKEN", "create-github-app-token"):
        assert word not in text


def test_the_release_job_uses_the_patch_of_the_prepare_job():
    jobs = load("release.yml")["jobs"]
    assert "prepare" in jobs["release"]["needs"]
    assert "prepare" in jobs["alert"]["needs"]
    (propose,) = [
        step["run"] for step in steps("release") if "--phase propose" in step.get("run", "")
    ]
    assert '--prepared "$RUNNER_TEMP/prepared"' in propose
    upload = steps("prepare")[-1]["with"]["name"]
    assert steps("prepare")[-2]["run"] in [step.get("run") for step in steps("release")]
    assert upload == "${{ steps.patch.outputs.name }}"


def test_a_failed_prepare_job_does_not_stop_the_release_of_other_branches():
    condition = load("release.yml")["jobs"]["release"]["if"]
    assert "!cancelled()" in condition
    assert "needs.plan.result == 'success'" in condition
    assert "needs.prepare.result" not in condition


def test_a_download_that_fails_fails_the_release_job():
    (download,) = [step for step in steps("release") if "download-artifact" in step.get("uses", "")]
    assert "continue-on-error" not in download


def test_alert_job_names_the_branch_of_a_failed_prepare_job(alert_job):
    (call,) = alert_job([failed("Release / Prepare release/2.4.x")], [])
    assert "Release of release/2.4.x failed" in call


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
    assert len(files) == 6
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


FAKE_GH = """#!/bin/bash
echo "$*" >>calls
case "$1 $2" in
  "api --paginate")
    file=jobs.json
    [[ "$3" == */runs/42/* ]] || file=newer-jobs.json
    jq -r "${@: -1}" "$file"
    if [[ $file == newer-jobs.json && -e broken-jobs ]]; then exit 1; fi
    ;;
  "run list")
    [[ -e broken-list ]] && exit 1
    jq -r "${@: -1}" runs.json
    ;;
  "issue list")
    cat issues.json
    ;;
  "issue create")
    [[ "$*" != *"$BROKEN"* ]]
    ;;
esac
"""


@pytest.fixture
def alert_job(tmp_path, monkeypatch):
    """Runs the script of the alert job with a `gh` that answers from files."""
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")

    def run(jobs, issues, broken="nothing", runs=(42,), newer=()):
        listed = [{"databaseId": number} for number in runs]
        (tmp_path / "runs.json").write_text(json.dumps(listed))
        (tmp_path / "newer-jobs.json").write_text(json.dumps({"jobs": list(newer)}))
        (tmp_path / "jobs.json").write_text(json.dumps({"jobs": jobs}))
        (tmp_path / "issues.json").write_text(json.dumps(issues))
        env = os.environ | {
            "PATH": f"{gh.parent}:{os.environ['PATH']}",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_RUN_ATTEMPT": "1",
            "RUNNER_TEMP": str(tmp_path),
            "BROKEN": broken,
        }
        script = steps("alert")[0]["run"]
        options = ["--noprofile", "--norc", "-eo", "pipefail", "-c", script]
        done = subprocess.run(["bash", *options], cwd=tmp_path, env=env, check=False)
        assert (done.returncode != 0) is (broken != "nothing")
        calls = (tmp_path / "calls").read_text().splitlines()
        return [call for call in calls if call.startswith(("issue create", "issue comment"))]

    return run


def failed(name, conclusion="failure", steps=1):
    return {"name": name, "conclusion": conclusion, "steps": [{}] * steps}


def issue(branch, body, *comments):
    return {
        "number": 7,
        "title": f"Release of {branch} failed",
        "body": body,
        "comments": [{"body": text} for text in comments],
    }


def test_alert_job_opens_an_issue_for_each_failed_branch(alert_job):
    calls = alert_job(
        [
            failed("Release / Plan", "success"),
            failed("Release / Release main", "cancelled"),
            failed("Release release/2.10.x"),
            failed("Release / Release release/2.4.x", "success"),
            failed("Release / Alert", None),
        ],
        [],
    )
    assert len(calls) == 2
    assert "Release of main failed" in calls[0]
    assert "Release of release/2.10.x failed" in calls[1]
    assert all("https://github.com/owner/repo/actions/runs/42" in call for call in calls)


def test_alert_job_says_nothing_about_a_job_that_a_newer_run_replaced(alert_job):
    name = "Release / Release main"
    jobs = [failed(name, "cancelled", steps=0)]
    assert alert_job(jobs, [], runs=(43, 42), newer=[failed(name, "success")]) == []


@pytest.mark.parametrize(
    ("steps", "runs", "newer"),
    [
        (3, (43, 42), "Release / Release main"),
        (0, (43, 42), "Release / Release release/2.4.x"),
        (0, (43, 42), "Release / Release ${{ matrix.branch }}"),
        (0, (42, 41), "Release / Release main"),
        (0, (), "Release / Release main"),
    ],
    ids=["it ran", "another branch", "dry run", "only older runs", "no run listed"],
)
def test_alert_job_reports_a_cancelled_job_that_no_run_replaced(alert_job, steps, runs, newer):
    jobs = [failed("Release / Release main", "cancelled", steps=steps)]
    (call,) = alert_job(jobs, [], runs=runs, newer=[failed(newer, "success")])
    assert "Release of main failed" in call


def test_alert_job_reports_a_cancelled_job_when_it_cannot_list_the_runs(alert_job, tmp_path):
    (tmp_path / "broken-list").touch()
    (call,) = alert_job([failed("Release / Release main", "cancelled", steps=0)], [])
    assert "Release of main failed" in call


def test_alert_job_reports_a_cancelled_plan_job_that_a_newer_run_also_holds(alert_job):
    jobs = [failed("Release / Plan", "cancelled", steps=0)]
    (call,) = alert_job(jobs, [], runs=(43, 42), newer=[failed("Release / Plan", "success")])
    assert "Release of main failed" in call


def test_alert_job_reports_a_cancelled_job_that_the_newer_run_skipped(alert_job):
    name = "Release / Release main"
    jobs = [failed(name, "cancelled", steps=0)]
    (call,) = alert_job(jobs, [], runs=(43, 42), newer=[failed(name, "skipped", steps=0)])
    assert "Release of main failed" in call


def test_alert_job_ignores_the_names_of_a_run_that_it_cannot_read_fully(alert_job, tmp_path):
    (tmp_path / "broken-jobs").touch()
    name = "Release / Release main"
    jobs = [failed(name, "cancelled", steps=0)]
    (call,) = alert_job(jobs, [], runs=(43, 42), newer=[failed(name, "success")])
    assert "Release of main failed" in call


RELEASE_JOBS = [
    "Release / Release main",
    "Release release/2.4.x",
    "Release / Release release/3.0.x",
]
JOB_NAMES = st.sampled_from([*RELEASE_JOBS, "Release / Plan", "Release / Alert"])


@settings(max_examples=30, deadline=None)
@given(
    jobs=st.lists(
        st.tuples(
            st.sampled_from(["failure", "cancelled", "timed_out"]), st.integers(0, 2), JOB_NAMES
        )
    ),
    newer=st.sets(JOB_NAMES),
)
def test_the_filter_drops_only_a_release_job_that_never_started_and_has_a_newer_one(
    tmp_path_factory, jobs, newer
):
    folder = tmp_path_factory.mktemp("filter")
    (folder / "newer").write_text("".join(f"{name}\n" for name in sorted(newer)))
    (folder / "conclusions").write_text("".join(f"{c} {s} {n}\n" for c, s, n in jobs))
    found = re.search(r"awk '(.*?)' \\\n", steps("alert")[0]["run"], re.DOTALL)
    assert found is not None
    files = [str(folder / "newer"), str(folder / "conclusions")]
    command = ["awk", found.group(1), *files]
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    assert done.stdout.splitlines() == [
        name
        for conclusion, started, name in jobs
        if not (conclusion == "cancelled" and not started and name in newer & set(RELEASE_JOBS))
    ]


def test_setup_action_installs_cr_from_its_own_repo_and_links_it(tmp_path):
    repo, workspace = tmp_path / "repo", tmp_path / "workspace"
    (repo / "actions" / "setup-cr").mkdir(parents=True)
    workspace.mkdir()
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text('#!/bin/bash\necho "$*" >"$RECORD"\n')
    uv.chmod(0o755)
    action = yaml.safe_load((ROOT / "actions" / "setup-cr" / "action.yml").read_text())
    env = os.environ | {
        "PATH": f"{uv.parent}:{os.environ['PATH']}",
        "ACTION": str(repo / "actions" / "setup-cr"),
        "GITHUB_WORKSPACE": str(workspace),
        "RECORD": str(tmp_path / "call"),
    }
    script = action["runs"]["steps"][-1]["run"]
    subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], env=env, check=True
    )
    root = repo.resolve()
    assert (tmp_path / "call").read_text() == f"sync --directory {root} --locked --no-dev\n"
    assert (workspace / "tool").resolve() == root


def test_alert_job_uses_main_for_a_failed_plan(alert_job):
    (call,) = alert_job([failed("Release / Plan")], [])
    assert "Release of main failed" in call


def test_alert_job_adds_to_the_open_issue(alert_job):
    (call,) = alert_job([failed("Release main")], [issue("main", "an older run")])
    assert call.startswith("issue comment 7 ")


def test_alert_job_does_not_repeat_the_alert_of_cr(alert_job):
    text = alert_markdown("main", "CI failed")
    assert alert_job([failed("Release main")], [issue("main", text)]) == []
    assert alert_job([failed("Release main")], [issue("main", "old", "older", text)]) == []


def test_alert_job_goes_on_after_a_failed_call(alert_job):
    jobs = [failed("Release main"), failed("Release release/2.4.x")]
    calls = alert_job(jobs, [], broken="Release of main failed")
    assert "Release of release/2.4.x failed" in calls[1]


def test_alert_job_with_an_unknown_job_name_uses_main(alert_job):
    (call,) = alert_job([failed("Release ${{ matrix.branch }}")], [])
    assert "Release of main failed" in call
