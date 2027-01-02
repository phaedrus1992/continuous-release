import json
from dataclasses import replace
from datetime import date
from importlib.resources import files

import pytest
from jsonschema import Draft202012Validator

from continuous_release import cli
from continuous_release.commands import CommandError
from continuous_release.versions import Version

V = Version.parse
CONFIG = 'ci_workflow = "ci.yml"\npublish_workflow = "publish.yml"\nversion_files = ["VERSION"]\n'


@pytest.fixture
def project(world, monkeypatch, tmp_path):
    """A world whose runner stands in the checkout of the caller."""
    (world.dev.path / ".github").mkdir()
    world.write(".github/continuous-release.toml", CONFIG, "chore: set up releases")
    world.run.git("fetch", "-q", "origin")
    world.run.git("checkout", "-q", "--detach", "origin/main")
    monkeypatch.chdir(world.run.path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("CR_APP_SLUG", "my-app")
    monkeypatch.setattr(cli, "_today", lambda: world.today)
    monkeypatch.setattr(cli, "GhForge", lambda repo, app=None: world.forge)
    monkeypatch.setattr(cli, "WAITS", world.waits)
    return world


def plans(capsys, *args):
    capsys.readouterr()
    assert cli.main(["plan", "--json", *args]) == 0
    return json.loads(capsys.readouterr().out)["plans"]


def output(tmp_path):
    path = tmp_path / "output"
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize("args", [[], ["--json"], ["--branch", "main", "--version", "3.0.0"]])
def test_plan_writes_nothing(project, args):
    project.commit("feat: x")
    before = project.refs()
    assert cli.main(["plan", *args]) == 0
    assert project.refs() == before
    assert (project.forge.prs, project.forge.releases, project.forge.alerts) == ([], {}, {})


def test_plan_json_matches_the_schema(project, capsys):
    project.commit("feat: x")
    capsys.readouterr()
    assert cli.main(["plan", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    schema = files("continuous_release").joinpath("plan.schema.json").read_text()
    Draft202012Validator(json.loads(schema)).validate(data)
    assert data["plans"][0]["version"] == "2.5.0"


def test_plan_covers_each_branch(project, capsys):
    project.release("main")
    project.commit("fix: old", "release/2.4.x")
    found = plans(capsys)
    assert [(item["branch"], item["version"], item["work"]) for item in found] == [
        ("main", None, False),
        ("release/2.4.x", "2.4.2", True),
    ]
    assert [item["branch"] for item in plans(capsys, "--branch", "main")] == ["main"]


def test_asked_version_with_all_branches_is_for_main(project, capsys):
    project.release("main")
    found = plans(capsys, "--branch", "all", "--version", "2.7.0")
    assert [item["version"] for item in found] == ["2.7.0", None]


@pytest.mark.parametrize("step", ["pr", "publish"])
def test_unfinished_release_and_open_alert_need_a_run(project, capsys, step):
    project.mark((2, 4), project.today)
    assert plans(capsys, "--branch", "main")[0]["work"] is False
    if step == "publish":
        project.forge.raise_alert("main", "failed")
    else:
        project.commit("docs: x", "continuous-release/main")
    assert plans(capsys, "--branch", "main")[0]["work"] is True


def test_plan_markdown_shows_the_version_the_cut_and_the_changes(project, capsys):
    project.commit("feat: new thing")
    capsys.readouterr()
    assert cli.main(["plan"]) == 0
    text = capsys.readouterr().out
    for part in ("| `main` | 2.4.1 | 2.5.0 |", "release/2.4.x", "- new thing ("):
        assert part in text


def test_plan_markdown_shows_the_first_release_notice(project, capsys):
    for repo in (project.origin, project.run):
        repo.git("update-ref", "-d", "refs/tags/v2.4.1")
    capsys.readouterr()
    assert cli.main(["plan"]) == 0
    assert "0.1.0" in capsys.readouterr().out


def test_plan_markdown_shows_the_end_and_the_refusal(project, capsys):
    project.mark((2, 4), date(2025, 1, 7))
    project.commit("feat: too much", "release/2.4.x")
    capsys.readouterr()
    assert cli.main(["plan", "--branch", "release/2.4.x"]) == 0
    text = capsys.readouterr().out
    assert "patch only" in text and "support is over" in text


def test_release_in_one_call(project):
    project.commit("feat: x")
    assert cli.main(["release", "--branch", "main"]) == 0
    assert project.releases() == [V("2.4.1"), V("2.5.0")]


def test_release_in_phases(project):
    project.commit("feat: x")
    for args in (
        ["wait", "--branch", "main", "--for", "head"],
        ["release", "--branch", "main", "--phase", "propose"],
        ["wait", "--branch", "main", "--for", "ci"],
        ["release", "--branch", "main", "--phase", "land"],
        ["wait", "--branch", "main", "--for", "publish"],
        ["release", "--branch", "main", "--phase", "publish"],
    ):
        assert cli.main(args) == 0, args
    assert project.forge.release_state(V("2.5.0")) == "published"


def test_asked_version_in_phases(project):
    project.commit("feat: x")
    for phase in ("propose", "land", "publish"):
        args = ["release", "--branch", "main", "--version", "3.0.0", "--phase", phase]
        assert cli.main(args) == 0, phase
    assert project.releases() == [V("2.4.1"), V("3.0.0")]


def test_failed_release_raises_the_alert_and_exits_1(project, capsys, tmp_path):
    project.forge.results["ci.yml", project.commit("feat: x")] = "failure"
    assert cli.main(["release", "--branch", "main"]) == 1
    (text,) = project.forge.alerts["main"]
    assert "ci.yml failed" in text
    assert "https://github.com/owner/repo/actions/runs/42" in text
    assert "ci.yml failed" in capsys.readouterr().err
    assert output(tmp_path) == "alerted=true\n"


def test_alert_that_fails_leaves_the_next_step_to_raise_it(project, monkeypatch, capsys, tmp_path):
    def fail(*_):
        raise CommandError("no access to issues")

    project.forge.results["ci.yml", project.commit("feat: x")] = "failure"
    monkeypatch.setattr(project.forge, "raise_alert", fail)
    assert cli.main(["release", "--branch", "main"]) == 1
    assert "no access to issues" in capsys.readouterr().err
    assert output(tmp_path) == ""


def test_broken_configuration_raises_the_alert(project):
    (project.run.path / ".github" / "continuous-release.toml").write_text("x = 1\n")
    assert cli.main(["release", "--branch", "main"]) == 1
    assert "unknown key" in project.forge.alerts["main"][0]


def test_good_release_clears_the_alert(project):
    project.forge.raise_alert("main", "failed")
    project.forge.raise_alert("release/2.4.x", "failed")
    project.commit("feat: x")
    assert cli.main(["release", "--branch", "main", "--phase", "propose"]) == 0
    assert project.forge.alert_open("main")
    assert cli.main(["release", "--branch", "main"]) == 0
    assert list(project.forge.alerts) == ["release/2.4.x"]


def test_other_version_than_the_asked_one_is_said(project, capsys):
    project.commit("feat: x")
    assert cli.main(["release", "--branch", "main", "--phase", "propose"]) == 0
    assert cli.main(["release", "--branch", "main", "--phase", "land"]) == 0
    capsys.readouterr()
    assert cli.main(["release", "--branch", "main", "--version", "3.0.0"]) == 0
    text = capsys.readouterr().out
    assert "released 2.5.0" in text and "::warning::3.0.0" in text


def test_wait_that_reaches_its_limit_raises_the_alert(project, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "WAITS", replace(project.waits, ci_minutes=0))
    project.forge.results["ci.yml", project.commit("feat: x")] = "running"
    assert cli.main(["wait", "--branch", "main", "--for", "head"]) == 1
    assert "ci.yml did not end" in project.forge.alerts["main"][0]
    assert "alerted=true\n" in output(tmp_path)


def test_wait_gives_the_commit_to_the_next_phase(project, tmp_path):
    checked = project.commit("feat: x")
    assert cli.main(["wait", "--branch", "main", "--for", "head"]) == 0
    assert output(tmp_path) == f"commit={checked}\n"
    project.commit("fix: late")
    args = ["release", "--branch", "main", "--phase", "propose", "--commit", checked]
    assert cli.main(args) == 0
    assert "late" not in project.forge.bodies[1]


def test_alert_that_cannot_close_does_not_fail_the_release(project, monkeypatch, capsys, tmp_path):
    def fail(_):
        raise CommandError("no access to issues")

    project.commit("feat: x")
    monkeypatch.setattr(project.forge, "clear_alert", fail)
    assert cli.main(["release", "--branch", "main"]) == 0
    assert "::warning::Cannot close the alert of main" in capsys.readouterr().out
    assert output(tmp_path) == ""


def test_broken_branch_does_not_stop_the_plan_of_another(project, capsys):
    project.release("main")
    project.origin.git("tag", "lts/1.9", "main")
    project.commit("fix: old", "release/2.4.x")
    found = {item["branch"]: item for item in plans(capsys)}
    assert "lts/1.9" in found["main"]["refused"]
    assert found["main"]["work"] is True
    assert found["release/2.4.x"]["version"] == "2.4.2"


def test_plan_of_a_branch_that_origin_does_not_have(project, capsys):
    assert cli.main(["plan", "--branch", "release/9.9.x"]) == 1
    assert "release/9.9.x" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["release", "--branch", "release/2.4.x", "--version", "2.4.2"],
        ["plan", "--branch", "release/2.4.x", "--version", "2.4.2"],
        ["release", "--branch", "main", "--version", "soon"],
        ["release", "--branch", "all"],
        ["release", "--branch", "topic"],
        ["release"],
        ["wait", "--branch", "main", "--for", "luck"],
        ["release", "--branch", "main", "--commit", "abc"],
        ["is-highest", "soon"],
    ],
)
def test_bad_usage(project, args):
    with pytest.raises(SystemExit) as stop:
        cli.main(args)
    assert stop.value.code == 2


@pytest.mark.parametrize("name", ["CR_APP_SLUG", "GITHUB_REPOSITORY"])
def test_missing_environment_is_bad_usage(project, monkeypatch, capsys, name):
    monkeypatch.delenv(name)
    with pytest.raises(SystemExit) as stop:
        cli.main(["release", "--branch", "main"])
    assert stop.value.code == 2
    assert name in capsys.readouterr().err


def test_alert_takes_its_text_from_the_environment(project, monkeypatch):
    monkeypatch.setenv("ALERT_TEXT", "no token")
    monkeypatch.delenv("CR_APP_SLUG")
    assert cli.main(["alert", "--branch", "main", "--text-env", "ALERT_TEXT"]) == 0
    assert "no token" in project.forge.alerts["main"][0]


def test_alert_for_all_branches_goes_to_main(project, monkeypatch):
    monkeypatch.setenv("ALERT_TEXT", "no token")
    assert cli.main(["alert", "--branch", "all", "--text-env", "ALERT_TEXT"]) == 0
    assert list(project.forge.alerts) == ["main"]


def test_error_text_cannot_leave_its_block(project, monkeypatch):
    monkeypatch.setenv("ALERT_TEXT", "a\n```\n@someone")
    assert cli.main(["alert", "--branch", "main", "--text-env", "ALERT_TEXT"]) == 0
    assert "````\na\n```\n@someone\n````" in project.forge.alerts["main"][0]


def test_check_messages(project, capsys):
    start = project.dev.git("rev-parse", "HEAD")
    project.commit("fix: good")
    project.run.git("fetch", "-q", "origin")
    assert cli.main(["check-messages", f"{start}..origin/main"]) == 0
    bad = project.commit("Bad one")
    project.commit("feat: good again", body="body")
    project.run.git("fetch", "-q", "origin")
    capsys.readouterr()
    assert cli.main(["check-messages", f"{start}..origin/main"]) == 1
    text = capsys.readouterr().err
    assert text.count("type(scope): subject") == 1
    assert bad[:7] in text


def test_check_messages_with_a_bad_range(project, capsys):
    assert cli.main(["check-messages", "--", "--output=x"]) == 1
    assert not (project.run.path / "x").exists()


@pytest.mark.parametrize(
    ("tag", "want"), [("v2.5.0", "true"), ("v2.4.1", "false"), ("v2.4.2", "false")]
)
def test_is_highest(project, capsys, tag, want):
    project.dev.git("push", "-q", "origin", "HEAD:refs/tags/v2.5.0", "HEAD:refs/tags/v2.10")
    assert "v2.5.0" not in project.run.git("tag", "--list")
    capsys.readouterr()
    assert cli.main(["is-highest", tag]) == 0
    assert capsys.readouterr().out == f"{want}\n"


def test_plan_help_documents_the_json(capsys):
    with pytest.raises(SystemExit):
        cli.main(["plan", "--help"])
    text = capsys.readouterr().out
    schema = json.loads(files("continuous_release").joinpath("plan.schema.json").read_text())
    for name in schema["$defs"]["plan"]["required"]:
        assert f"{name}:" in text
    example = text[text.index("{") : text.rindex("}") + 1]
    Draft202012Validator(schema).validate(json.loads(example))


def test_long_error_keeps_its_block_and_the_link(project, monkeypatch):
    monkeypatch.setenv("ALERT_TEXT", "x" * 200_000)
    assert cli.main(["alert", "--branch", "main", "--text-env", "ALERT_TEXT"]) == 0
    text = project.forge.alerts["main"][0]
    assert len(text) < 60_000
    assert "x\n```\n" in text and "/actions/runs/42" in text


def test_wait_takes_the_new_head_when_a_push_cancelled_ci(project, monkeypatch, tmp_path):
    old = project.commit("feat: x")
    real = cli.release.wait_for_head
    heads = []

    def wait(job, end):
        real(job, end)
        if not heads:
            project.forge.results["ci.yml", old] = "cancelled"
            heads.append(project.commit("fix: more"))

    monkeypatch.setattr(cli.release, "wait_for_head", wait)
    assert cli.main(["wait", "--branch", "main", "--for", "head"]) == 0
    assert output(tmp_path) == f"commit={heads[0]}\n"


def test_wait_for_the_head_of_an_asked_version(project, monkeypatch):
    monkeypatch.setattr(cli, "WAITS", replace(project.waits, ci_minutes=0))
    project.forge.results["ci.yml", project.commit("docs: x")] = "running"
    args = ["wait", "--branch", "main", "--for", "head"]
    assert cli.main(args) == 0
    assert cli.main([*args, "--version", "3.0.0"]) == 1


def test_propose_gives_its_version_to_the_next_phases(project, tmp_path):
    project.commit("feat: x")
    assert cli.main(["release", "--branch", "main", "--phase", "propose"]) == 0
    assert output(tmp_path) == "proposed=2.5.0\n"
    project.forge.close_pr(project.forge.version_pr("main"), "by hand")
    args = ["release", "--branch", "main", "--proposed", "2.5.0", "--phase", "publish"]
    assert cli.main(args) == 1
    assert "2.5.0" in project.forge.alerts["main"][0]


def test_lost_lts_branch_raises_its_alert(project, capsys):
    project.commit("feat: x")
    project.release("main")
    project.origin.git("update-ref", "-d", "refs/heads/release/2.4.x")
    found = {item["branch"]: item for item in plans(capsys)}
    assert found["release/2.4.x"]["work"] is True
    assert "lts/X.Y" in found["release/2.4.x"]["refused"]
    assert found["main"]["refused"] is None
    assert cli.main(["wait", "--branch", "release/2.4.x", "--for", "head"]) == 1
    assert "release/2.4.x" in project.forge.alerts


def test_branch_that_an_earlier_run_ended_is_no_failure(project, capsys):
    project.mark((2, 4), date(2025, 1, 7))
    project.release("release/2.4.x")
    project.forge.raise_alert("release/2.4.x", "old")
    assert [item["branch"] for item in plans(capsys)] == ["main"]
    assert cli.main(["wait", "--branch", "release/2.4.x", "--for", "head"]) == 0
    for phase in ("propose", "land", "publish"):
        assert cli.main(["release", "--branch", "release/2.4.x", "--phase", phase]) == 0
    assert project.forge.alerts == {}


def test_each_pass_of_the_head_wait_shares_one_limit(project, monkeypatch):
    project.commit("feat: x")
    ends = []

    def wait(job, end):
        ends.append(end)
        if len(ends) < 3:
            project.forge.results["ci.yml", job.plan.head] = "cancelled"
            project.commit("fix: more")

    monkeypatch.setattr(cli.release, "wait_for_head", wait)
    assert cli.main(["wait", "--branch", "main", "--for", "head"]) == 0
    assert len(ends) == 3 and len(set(ends)) == 1


def test_head_wait_ends_when_its_time_is_over(project, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "WAITS", replace(project.waits, ci_minutes=0))
    old = project.commit("feat: x")
    project.forge.results["ci.yml", old] = "cancelled"
    project.commit("fix: more")
    monkeypatch.setattr(cli.release, "is_replaced", lambda job, end: True)
    assert cli.main(["wait", "--branch", "main", "--for", "head"]) == 0
    assert output(tmp_path).count("commit=") == 1


def test_prepare_writes_the_patch_that_release_takes(project, tmp_path):
    script = project.dev.path / "prepare.sh"
    script.write_text("#!/bin/sh\necho a >chart.txt\n")
    script.chmod(0o755)
    project.write(".github/continuous-release.toml", CONFIG + 'prepare = "prepare.sh"\n', "feat: x")
    project.run.git("fetch", "-q", "origin")
    project.run.git("checkout", "-q", "--detach", "origin/main")
    out = str(tmp_path / "prepared")
    assert cli.main(["prepare", "--branch", "main", "--out", out]) == 0
    args = ["release", "--branch", "main", "--phase", "propose", "--prepared", out]
    assert cli.main(args) == 0
    assert project.file(project.head("continuous-release/main"), "chart.txt") == "a"


def test_prepare_says_why_it_writes_no_patch(project, tmp_path, capsys):
    out = tmp_path / "prepared"
    assert cli.main(["prepare", "--branch", "main", "--out", str(out)]) == 0
    assert "main: no patch, because the project has no prepare script" in capsys.readouterr().out
    assert not out.exists()
