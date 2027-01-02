import time
from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from continuous_release import release
from continuous_release.commands import CommandError
from continuous_release.prepare import PrepareError
from continuous_release.release import ReleaseError
from continuous_release.survey import Request, plan_branch
from continuous_release.versions import Version

V = Version.parse
CUT = date(2026, 4, 7)


def job(world, branch="main", commit=None):
    world.run.git(
        "fetch", "-q", "--prune", "--tags", "origin", "+refs/heads/*:refs/remotes/origin/*"
    )
    plan = plan_branch(world.run.path, world.config, Request(branch, commit=commit), world.today)
    return release.Job(world.run.path, world.forge, world.config, plan, world.waits)


def test_release_of_main_from_start_to_end(world):
    world.commit("feat: x")
    assert world.release("main") == V("2.5.0")
    assert world.forge.release_state(V("2.5.0")) == "published"
    assert world.forge.latest == V("2.5.0")
    assert world.tag_target("v2.5.0") == world.version_commit("main")
    assert world.branches() == ["main", "release/2.4.x"]


def test_version_commit_holds_the_files_and_the_notes(world):
    world.commit("feat: x")
    world.release("main")
    today = datetime.now(UTC).date().isoformat()
    assert world.file("v2.5.0", "VERSION") == "2.5.0"
    changelog = world.file("v2.5.0", "CHANGELOG.md")
    assert changelog.startswith(f"# Changelog\n\n## [2.5.0] - {today}\n\n### Added\n\n- x (")
    assert world.notes("2.5.0") in changelog
    assert world.forge.bodies[1] == world.notes("2.5.0")


def test_the_checkout_of_the_runner_does_not_change(world):
    world.commit("feat: x")
    world.release("main")
    assert world.run.git("status", "--porcelain") == ""
    assert world.run.git("worktree", "list").count("\n") == 0


def test_nothing_to_do(world):
    world.mark((2, 4), CUT)
    world.commit("docs: x")
    before = world.refs()
    assert world.release("main") is None
    assert world.refs() == before


def test_cut_with_nothing_to_release(world):
    assert world.release("main") is None
    assert world.head("release/2.4.x") == world.tag_target("v2.4.1")
    message = world.origin.git("tag", "--list", "--format=%(contents)", "lts/2.4")
    assert "reason: quarter" in message.splitlines()


def test_change_merged_during_the_run_is_in_the_next_release(world):
    world.commit("feat: x")
    world.forge.before_merge = lambda: world.commit("fix: late")
    world.release("main")
    assert "late" not in world.notes("2.5.0")
    world.release("main")
    assert "late" in world.notes("2.5.1")


def test_first_release_with_an_asked_version(world):
    for repo in (world.origin, world.run):
        repo.git("update-ref", "-d", "refs/tags/v2.4.1")
    assert world.release("main", asked="0.1.0") == V("0.1.0")
    assert "start" in world.notes("0.1.0")
    assert world.branches() == ["main"]


def test_prepare_runs_before_the_commit(world):
    world.dev.git("config", "core.fileMode", "true")
    script = world.dev.path / "prepare.sh"
    script.write_text('#!/bin/sh\necho "$OLD_VERSION to $NEW_VERSION" > chart.txt\n')
    script.chmod(0o755)
    world.dev.git("add", "-A")
    world.commit("feat: x")
    world.config = replace(world.config, prepare="prepare.sh")
    world.release("main")
    assert world.file("v2.5.0", "chart.txt") == "2.4.1 to 2.5.0"


def test_hook_of_the_project_does_not_run(world):
    hook = world.run.path / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    world.commit("feat: x")
    assert world.release("main") == V("2.5.0")


def test_failed_version_pr_is_replaced(world):
    world.commit("feat: x")
    release.propose(job(world))
    old = world.head("continuous-release/main")
    world.forge.results["ci.yml", old] = "failure"
    world.commit("fix: repair")
    assert world.release("main") == V("2.5.0")
    assert [number for number, _ in world.forge.closed] == [1]
    assert "repair" in world.notes("2.5.0")


def test_version_pr_that_fails_now_stops_the_run(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.results["ci.yml", world.head("continuous-release/main")] = "failure"
    with pytest.raises(ReleaseError, match=r"ci\.yml.*#1"):
        release.land(job(world))
    assert world.releases() == [V("2.4.1")]


def test_asked_version_replaces_an_open_pr(world):
    world.commit("feat: x")
    release.propose(job(world))
    assert world.release("main", asked="2.7.0") == V("2.7.0")
    assert world.releases() == [V("2.4.1"), V("2.7.0")]
    assert len(world.forge.closed) == 1


def test_refused_version_keeps_an_open_pr(world):
    world.commit("feat: x")
    release.propose(job(world))
    with pytest.raises(ReleaseError, match=r"2\.4\.0"):
        world.release("main", asked="2.4.0")
    assert world.forge.closed == []
    assert world.release("main") == V("2.5.0")


@pytest.mark.parametrize("result", ["failure", "none", "running"])
def test_red_branch_head_stops_before_any_write(world, result):
    head = world.commit("feat: x")
    world.forge.results["ci.yml", head] = result
    before = world.refs()
    with pytest.raises(ReleaseError, match=r"ci\.yml.*main"):
        release.propose(job(world))
    assert world.refs() == before


def test_squash_merge_is_refused_before_the_tag(world):
    world.commit("feat: x")
    world.forge.squash = True
    with pytest.raises(ReleaseError, match="merge commit"):
        world.release("main")
    assert world.releases() == [V("2.4.1")]


def test_merge_asks_again_while_a_check_is_missing(world):
    world.commit("feat: x")
    world.forge.missing_checks = 3
    assert world.release("main") == V("2.5.0")


def test_merge_does_not_ask_forever(world):
    world.commit("feat: x")
    world.forge.missing_checks = 10**9
    world.waits = replace(world.waits, merge_minutes=0)
    with pytest.raises(ReleaseError, match=r"#1.*required"):
        world.release("main")


def test_failed_publish_keeps_the_draft(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.results["publish.yml", world.head("continuous-release/main")] = "failure"
    with pytest.raises(ReleaseError, match=r"publish\.yml.*v2\.5\.0"):
        world.release("main")
    assert world.forge.release_state(V("2.5.0")) == "draft"
    world.forge.results.clear()
    assert world.release("main") == V("2.5.0")
    assert world.forge.release_state(V("2.5.0")) == "published"


def test_project_with_no_publish_workflow(world):
    world.config = replace(world.config, publish_workflow=None)
    world.commit("feat: x")
    assert world.release("main") == V("2.5.0")
    assert "publish.yml" not in {workflow for workflow, _ in world.forge.asked}


def test_lts_release_does_not_take_latest(world):
    world.commit("feat: x")
    world.release("main")
    world.commit("fix: old", "release/2.4.x")
    assert world.release("release/2.4.x") == V("2.4.2")
    assert world.forge.latest == V("2.5.0")
    assert world.file("v2.4.2", "VERSION") == "2.4.2"


def test_refused_plan_is_an_error_and_writes_nothing(world):
    world.release("main")
    world.commit("feat: too much", "release/2.4.x")
    before = world.refs()
    with pytest.raises(ReleaseError, match="patch only"):
        world.release("release/2.4.x")
    assert world.refs() == before


def test_ended_branch_releases_and_is_then_deleted(world):
    world.mark((2, 4), date(2025, 1, 7))
    world.commit("fix: last", "release/2.4.x")
    assert world.release("release/2.4.x") == V("2.4.2")
    assert world.branches() == ["main"]
    assert world.releases() == [V("2.4.1"), V("2.4.2")]


def test_ended_branch_with_a_failed_release_stays(world):
    world.mark((2, 4), date(2025, 1, 7))
    head = world.commit("fix: last", "release/2.4.x")
    world.forge.results["ci.yml", head] = "failure"
    with pytest.raises(ReleaseError):
        world.release("release/2.4.x")
    assert "release/2.4.x" in world.branches()


def test_ended_branch_with_a_change_after_its_last_release_stays(world):
    world.mark((2, 4), date(2025, 1, 7))
    world.commit("fix: last", "release/2.4.x")
    world.forge.before_merge = lambda: world.commit("fix: late", "release/2.4.x")
    with pytest.raises(ReleaseError, match=r"release/2\.4\.x.*2\.4\.3"):
        world.release("release/2.4.x")
    assert "release/2.4.x" in world.branches()
    assert world.forge.release_state(V("2.4.2")) == "published"


def test_tag_on_another_commit_is_an_error(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.origin.git("update-ref", "refs/tags/v2.5.0", world.head("release/2.4.x"))
    with pytest.raises(ReleaseError, match=r"v2\.5\.0"):
        release.land(job(world))


def test_branch_that_moved_after_the_fetch_is_not_overwritten(world):
    world.commit("feat: x")
    state = job(world)
    world.commit("fix: other", "continuous-release/main")
    before = world.head("continuous-release/main")
    with pytest.raises(CommandError, match="git push"):
        release.propose(state)
    assert world.head("continuous-release/main") == before


def test_no_phase_waits_for_ci_or_for_the_publish_run(world, monkeypatch):
    def no_sleep(_):
        raise AssertionError("a phase must not wait")

    clock = SimpleNamespace(monotonic=time.monotonic, sleep=no_sleep)
    monkeypatch.setattr(release, "time", clock)
    head = world.commit("feat: x")
    world.forge.results["ci.yml", head] = "running"
    with pytest.raises(ReleaseError, match="running"):
        release.propose(job(world))
    world.forge.results.clear()
    release.propose(job(world))
    version_commit = world.head("continuous-release/main")
    world.forge.results["ci.yml", version_commit] = "running"
    with pytest.raises(ReleaseError, match="running"):
        release.land(job(world))
    world.forge.results = {("publish.yml", version_commit): "running"}
    release.land(job(world))
    with pytest.raises(ReleaseError, match="running"):
        release.publish(job(world))
    world.forge.results.clear()
    assert release.publish(job(world)) == V("2.5.0")


def test_publish_before_the_merge_is_an_error(world):
    world.commit("feat: x")
    release.propose(job(world))
    with pytest.raises(ReleaseError, match="#1"):
        release.publish(job(world))


class Answers(dict):
    """Gives each result once, then the last one."""

    def __init__(self, *results):
        super().__init__()
        self.left = list(results)

    def get(self, key, default=None):
        return self.left.pop(0) if len(self.left) > 1 else self.left[0]


def test_wait_for_ci_ends_with_the_run(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.results = Answers("running", "running", "failure")
    release.wait_for_ci(job(world))
    assert world.forge.results.left == ["failure"]


def test_wait_for_ci_also_waits_for_the_other_checks_of_the_pr(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.active = [True, True, False]
    release.wait_for_ci(job(world))
    assert world.forge.active == []


def test_wait_for_ci_gives_a_new_run_time_to_appear(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.waits = replace(world.waits, start_minutes=1)
    world.forge.results = Answers("none", "none", "success")
    release.wait_for_ci(job(world))
    assert world.forge.results.left == ["success"]


@pytest.mark.parametrize("proposed", [True, False])
def test_wait_for_ci_has_a_limit(world, proposed):
    world.commit("feat: x")
    if proposed:
        release.propose(job(world))
    world.forge.results = Answers("running")
    world.waits = replace(world.waits, ci_minutes=0)
    with pytest.raises(ReleaseError, match=r"ci\.yml.*0 minutes"):
        (release.wait_for_ci if proposed else release.wait_for_head)(job(world))


def test_wait_for_publish(world):
    world.commit("feat: x")
    release.wait_for_publish(job(world))
    release.propose(job(world))
    release.land(job(world))
    world.forge.results = Answers("running", "running", "success")
    release.wait_for_publish(job(world))
    assert world.forge.results.left == ["success"]
    world.forge.results = Answers("running")
    world.waits = replace(world.waits, publish_minutes=0)
    with pytest.raises(ReleaseError, match=r"publish\.yml.*v2\.5\.0"):
        release.wait_for_publish(job(world))


def test_wait_for_head_does_not_look_at_an_old_version_pr(world):
    """After a repair, the head needs its CI, and the failed pull request has none left."""
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.results["ci.yml", world.head("continuous-release/main")] = "failure"
    head = world.commit("fix: repair")
    world.forge.asked.clear()
    release.wait_for_head(job(world))
    assert world.forge.asked == [("ci.yml", head)]


def test_wait_for_head_with_nothing_to_release_does_not_ask(world):
    world.commit("docs: x")
    release.wait_for_head(job(world))
    assert world.forge.asked == []


def test_wait_for_ci_with_no_version_branch_does_not_ask(world):
    world.commit("feat: x")
    release.wait_for_ci(job(world))
    assert world.forge.asked == []


def test_change_merged_during_the_first_wait_is_in_the_next_release(world):
    checked = world.commit("feat: x")
    late = world.commit("fix: late")
    world.forge.results["ci.yml", late] = "running"
    state = job(world, commit=checked)
    release.wait_for_head(state)
    release.propose(state)
    release.land(job(world))
    release.publish(job(world))
    assert "late" not in world.notes("2.5.0")
    world.forge.results.clear()
    assert world.release("main") == V("2.5.1")


def test_commit_of_another_branch_is_refused(world):
    other = world.commit("feat: x", "topic")
    for commit in (other, "f" * 40):
        with pytest.raises(ValueError, match=commit):
            job(world, commit=commit)


@pytest.mark.parametrize("problem", ["conflict", "no run"])
def test_version_pr_that_cannot_merge_is_replaced(world, problem):
    world.commit("feat: x")
    release.propose(job(world))
    if problem == "conflict":
        world.forge.conflicts.add(1)
    else:
        world.forge.results["ci.yml", world.head("continuous-release/main")] = "none"
    # Two version commits of one second and one parent would have the same ID.
    world.commit("fix: more")
    assert world.release("main") == V("2.5.0")
    assert [number for number, _ in world.forge.closed] == [1]


def test_red_head_keeps_the_failed_version_pr(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.results["ci.yml", world.head("continuous-release/main")] = "failure"
    world.forge.results["ci.yml", world.commit("fix: no repair")] = "failure"
    with pytest.raises(ReleaseError, match="head of main"):
        release.propose(job(world))
    assert world.forge.closed == []


def test_version_pr_that_someone_closed_is_an_error(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.prs.clear()
    release.land(job(world))
    with pytest.raises(ReleaseError, match=r"continuous-release/main"):
        release.publish(job(world))
    assert world.release("main") == V("2.5.0")


def test_draft_of_another_app_is_an_error(world):
    world.commit("feat: x")
    release.propose(job(world))
    release.land(job(world))
    world.forge.prs.clear()
    with pytest.raises(ReleaseError, match="draft"):
        world.release("main")


def test_old_version_branch_with_nothing_to_release_is_deleted(world):
    world.mark((2, 4), CUT)
    world.commit("docs: x", "continuous-release/main")
    assert world.release("main") is None
    assert world.branches() == ["main", "release/2.4.x"]


def test_refused_change_is_an_error_after_the_older_release(world):
    world.release("main")
    world.commit("fix: old", "release/2.4.x")
    release.propose(job(world, "release/2.4.x"))
    world.commit("feat: too much", "release/2.4.x")
    release.land(job(world, "release/2.4.x"))
    with pytest.raises(ReleaseError, match="patch only"):
        release.publish(job(world, "release/2.4.x"))
    assert world.forge.release_state(V("2.4.2")) == "published"


def test_latest_looks_at_the_tags_of_origin_now(world):
    world.release("main")
    world.commit("fix: old", "release/2.4.x")
    release.propose(job(world, "release/2.4.x"))
    release.land(job(world, "release/2.4.x"))
    state = job(world, "release/2.4.x")
    world.origin.git("update-ref", "refs/tags/v2.5.0", world.head("main"))
    release.publish(state)
    assert world.forge.latest is None


def test_ended_branch_with_an_unreadable_commit_stays(world):
    world.mark((2, 4), date(2025, 1, 7))
    commit = world.commit("Fix crash on start", "release/2.4.x")
    with pytest.raises(ReleaseError, match=commit[:7]):
        world.release("release/2.4.x")
    assert "release/2.4.x" in world.branches()


def test_unreadable_commit_gives_a_notice(world):
    commits = [world.commit("Fix crash on start"), world.commit("Merge the two parsers")]
    notice = job(world).plan.notice or ""
    assert [commit[:7] in notice for commit in commits] == [True, True]


def test_damaged_mark_stops_its_own_branch_only(world):
    world.release("main")
    head = world.head("main")
    world.origin.git("update-ref", "refs/tags/lts/1.9", head)
    assert job(world, "release/2.4.x").plan.refused is None
    with pytest.raises(ValueError, match=r"lts/1\.9"):
        job(world)


def test_changelog_that_lost_its_section_stops_before_the_push(world):
    script = world.dev.path / "prepare.sh"
    script.write_text("#!/bin/sh\necho empty > CHANGELOG.md\n")
    script.chmod(0o755)
    world.dev.git("add", "-A")
    world.commit("feat: x")
    world.config = replace(world.config, prepare="prepare.sh")
    with pytest.raises(PrepareError, match=r"CHANGELOG\.md.*prepare"):
        world.release("main")
    assert "continuous-release/main" not in world.branches()


class Unstable(Answers):
    """Raises for each answer `None`."""

    def get(self, key, default=None):
        answer = super().get(key)
        if answer is None:
            raise CommandError("HTTP 502")
        return answer


def test_wait_goes_on_after_a_few_failed_reads(world):
    world.commit("feat: x")
    few = [None] * 4
    world.forge.results = Unstable(*few, "running", *few, "success")
    release.wait_for_head(job(world))
    assert world.forge.results.left == ["success"]


def test_wait_ends_when_each_read_fails(world):
    world.commit("feat: x")
    world.forge.results = Unstable(None)
    with pytest.raises(CommandError, match="502"):
        release.wait_for_head(job(world))


def test_merge_conflict_is_not_tried_again(world, monkeypatch):
    calls = []

    def conflict(pr):
        calls.append(pr)
        raise CommandError("cannot be cleanly created")

    world.commit("feat: x")
    monkeypatch.setattr(world.forge, "merge_pr", conflict)
    with pytest.raises(CommandError, match="cleanly"):
        world.release("main")
    assert len(calls) == 1


def test_each_ci_question_names_the_branch_of_the_run(world):
    """The same commit can have a run on another branch, and that run says nothing here."""
    world.commit("feat: x")
    world.release("main")
    assert set(world.forge.refs) == {"main", "continuous-release/main", "v2.5.0"}


def merge_by_hand(world, result):
    """A person merges the open version PR, and CI on its version commit has `result`."""
    pr = world.forge.version_pr("main")
    world.forge.results["ci.yml", pr.head] = result
    world.forge.merge_pr(pr)
    return pr


@pytest.mark.parametrize("result", ["failure", "cancelled", "none"])
def test_merged_version_pr_without_green_ci_gives_its_version_to_the_next_run(
    world, result, capsys
):
    world.commit("feat: x")
    proposed = release.propose(job(world))
    old = merge_by_hand(world, result)
    with pytest.raises(ReleaseError, match=r"2\.5\.0.*#1.*next run"):
        release.land(replace(job(world), proposed=proposed))
    assert world.releases() == [V("2.4.1")]
    assert world.forge.releases == {}
    world.commit("fix: repair")
    capsys.readouterr()
    assert world.release("main") == V("2.5.0")
    assert "#1" in capsys.readouterr().out
    assert world.tag_target("v2.5.0") != old.head
    assert "repair" in world.notes("2.5.0")
    assert world.file("main", "CHANGELOG.md").count("## [") == 1
    assert world.release("main") is None


def test_higher_version_removes_the_section_of_the_abandoned_one(world):
    world.commit("feat: x")
    release.propose(job(world))
    merge_by_hand(world, "failure")
    world.commit("feat!: y")
    assert world.release("main") == V("3.0.0")
    changelog = world.file("v3.0.0", "CHANGELOG.md")
    assert changelog.count("## [") == 1 and "## [3.0.0]" in changelog
    assert world.file("v3.0.0", "VERSION") == "3.0.0"
    assert world.release("main") is None


def test_abandoned_version_still_needs_a_green_branch(world):
    world.commit("feat: x")
    release.propose(job(world))
    merge_by_hand(world, "failure")
    world.forge.results["ci.yml", world.head("main")] = "failure"
    with pytest.raises(ReleaseError, match="head of main"):
        world.release("main")
    assert len(world.forge.bodies) == 1


def test_merged_version_pr_with_a_running_ci_is_not_abandoned(world):
    world.commit("feat: x")
    release.propose(job(world))
    pr = merge_by_hand(world, "running")
    world.origin.git("update-ref", "-d", "refs/heads/continuous-release/main")
    assert release.propose(job(world)) == V("2.5.0")
    world.forge.asked.clear()
    world.forge.results = Answers("running", "running", "success")
    release.wait_for_ci(job(world))
    assert set(world.forge.asked) == {("ci.yml", pr.head)}
    assert world.release("main") == V("2.5.0")
    assert world.tag_target("v2.5.0") == pr.head


def test_tag_that_a_person_pushed_accepts_the_merged_version(world):
    world.commit("feat: x")
    release.propose(job(world))
    pr = merge_by_hand(world, "failure")
    world.origin.git("update-ref", "refs/tags/v2.5.0", pr.head)
    assert world.release("main") == V("2.5.0")
    assert world.tag_target("v2.5.0") == pr.head


def test_abandoned_asked_version_with_nothing_to_release_is_no_error(world):
    world.mark((2, 4), CUT)
    release.propose(replace(job(world), plan=asked_plan(world, "3.0.0")))
    merge_by_hand(world, "failure")
    assert world.release("main") is None
    assert world.release("main", asked="3.0.0") == V("3.0.0")


def asked_plan(world, version):
    request = Request("main", V(version))
    return plan_branch(world.run.path, world.config, request, world.today)


@pytest.mark.parametrize("phase", [release.land, release.publish])
def test_version_pr_that_someone_closed_and_deleted_is_an_error(world, phase):
    world.commit("feat: x")
    proposed = release.propose(job(world))
    world.forge.close_pr(world.forge.version_pr("main"), "by hand")
    with pytest.raises(ReleaseError, match=r"2\.5\.0.*closed"):
        phase(replace(job(world), proposed=proposed))


def test_release_that_a_person_published_by_hand_is_no_error(world):
    world.commit("feat: x")
    proposed = release.propose(job(world))
    release.land(job(world))
    world.forge.publish_release(V("2.5.0"), latest=True)
    assert release.publish(replace(job(world), proposed=proposed)) is None


def test_conflict_that_github_computes_first_is_found(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.conflicts.add(1)
    world.forge.unknown_conflicts = 2
    world.commit("fix: more")
    release.propose(job(world))
    assert [number for number, _ in world.forge.closed] == [1]


def test_cancelled_version_pr_is_replaced(world):
    world.commit("feat: x")
    release.propose(job(world))
    world.forge.results["ci.yml", world.head("continuous-release/main")] = "cancelled"
    world.commit("fix: more")
    release.propose(job(world))
    assert [number for number, _ in world.forge.closed] == [1]


@pytest.mark.parametrize(
    ("result", "moved", "want"),
    [("cancelled", True, True), ("cancelled", False, False), ("failure", True, False)],
)
def test_is_replaced(world, result, moved, want):
    world.forge.results["ci.yml", world.commit("feat: x")] = result
    state = job(world)
    if moved:
        world.commit("fix: more")
    assert release.is_replaced(state) is want


def test_cancelled_head_names_the_fix(world):
    world.forge.results["ci.yml", world.commit("feat: x")] = "cancelled"
    with pytest.raises(ReleaseError, match="cancelled.*Start that run again"):
        release.propose(job(world))


def test_merged_changelog_without_the_section_does_not_stop_the_release(world, capsys):
    world.commit("feat: x")
    release.propose(job(world))
    pr = world.forge.version_pr("main")
    notes = release._notes(world.run.path, replace(pr, version=V("9.9.9")))
    assert notes == "The change list of 9.9.9 is missing from CHANGELOG.md."
    assert "::warning::" in capsys.readouterr().out


def test_deleted_lts_branch_does_not_free_its_quarter(world):
    world.commit("feat: x")
    world.release("main")
    world.origin.git("update-ref", "-d", "refs/heads/release/2.4.x")
    assert job(world).plan.cut is None


def test_is_replaced_goes_on_after_a_failed_read(world):
    world.commit("feat: x")
    state = job(world)
    world.commit("fix: more")
    world.forge.results = Unstable(None, None, "cancelled")
    assert release.is_replaced(state) is True


def test_is_replaced_with_nothing_to_release_does_not_ask(world):
    world.commit("docs: x")
    assert release.is_replaced(job(world)) is False
    assert world.forge.asked == []


def test_changelog_section_of_another_tool_stays(world, monkeypatch):
    """A project can hold version commits with no tag from the time before this tool."""
    text = "# Changelog\n\n## [2.4.9] - 2026-01-06\n\n- by another tool\n"
    with monkeypatch.context() as patch:
        patch.setenv("GIT_COMMITTER_EMAIL", "other@example.com")
        world.write("CHANGELOG.md", text, "chore(release): 2.4.9")
    world.commit("feat: x")
    world.release("main")
    assert "- by another tool" in world.file("v2.5.0", "CHANGELOG.md")


def test_notice_names_both_problems_and_counts_the_rest(world):
    for at in range(12):
        world.commit(f"Change number {at}")
    notice = job(world).plan.notice or ""
    assert "and 2 more" in notice
    assert "second line" in notice


def test_plan_counts_the_commits_since_the_last_release(world):
    before = job(world).plan.commits
    world.commit("feat: x")
    world.commit("docs: y")
    assert job(world).plan.commits == before + 2


def test_unreadable_commit_before_the_first_release_gives_a_notice(world):
    for repo in (world.origin, world.run):
        repo.git("tag", "-d", "v2.4.1")
    commit = world.commit("Fix crash on start")
    notice = job(world).plan.notice or ""
    assert "no release yet" in notice
    assert commit[:7] in notice


def test_plan_counts_no_commit_right_after_a_release(world):
    world.commit("feat: x")
    world.release("main")
    assert job(world).plan.commits == 0
