import json
import subprocess

import pytest
from hypothesis import given
from hypothesis import strategies as st

from continuous_release.commands import CommandError
from continuous_release.forge import (
    _CUT_NOTE,
    BODY_LIMIT,
    ForgeError,
    GhForge,
    VersionPr,
    _fit,
    subject_version,
    version_subject,
)
from continuous_release.versions import Version

SHA = "a" * 40
NEW = Version(2, 5, 0)


class Gh:
    """Stands in for `subprocess.run`, with the output that `gh` gave for a real repo."""

    def __init__(self):
        self.calls = []
        self.stdin = []
        self.answers = []

    def on(self, *words, out="", error=None):
        self.answers.append((words, out if isinstance(out, str) else json.dumps(out), error))

    def __call__(self, argv, **options):
        self.calls.append(argv)
        self.stdin.append(options["input"])
        for words, out, error in self.answers:
            if all(word in argv for word in words):
                if error is not None:
                    raise subprocess.CalledProcessError(1, argv, out, error)
                return subprocess.CompletedProcess(argv, 0, out, "")
        raise AssertionError(f"no recorded output for {argv}")

    def argv(self, *words):
        return next(argv for argv in self.calls if all(word in argv for word in words))


@pytest.fixture
def gh(monkeypatch):
    fake = Gh()
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


@pytest.fixture
def forge():
    return GhForge("Owner/repo", app="my-app")


def pull(number=7, *, login="my-app[bot]", repo="owner/repo", merged=None, state="open"):
    return {
        "number": number,
        "title": "chore(release): 9.9.9",
        "state": state,
        "merged_at": merged,
        "user": {"login": login, "type": "Bot" if login.endswith("[bot]") else "User"},
        "head": {"sha": SHA, "repo": None if repo is None else {"full_name": repo}},
    }


def push(login="my-app[bot]", after=SHA):
    return {"after": after, "actor": login and {"login": login}}


def record_pulls(gh, *pulls, subject="chore(release): 2.5.0", pushes=None):
    gh.on("api", "repos/Owner/repo/activity", out=[push()] if pushes is None else pushes)
    commit = {"sha": SHA, "commit": {"message": subject}}
    gh.on("api", f"repos/Owner/repo/commits/{SHA}", out=commit)
    for item in pulls:
        gh.on("api", f"repos/Owner/repo/pulls/{item['number']}/commits", out=[[commit]])
    gh.on("api", "repos/Owner/repo/pulls", out=list(pulls))


def test_open_pr_of_the_app_is_found(gh, forge):
    record_pulls(gh, pull(9), pull(7, merged="2026-01-06T15:00:00Z", state="closed"))
    assert forge.version_pr("release/2.4.x") == VersionPr(9, SHA, NEW, "open")
    argv = gh.argv("repos/Owner/repo/pulls")
    assert "head=Owner:continuous-release/release/2.4.x" in argv
    assert "base=release/2.4.x" in argv


def test_last_merged_pr_is_found(gh, forge):
    record_pulls(
        gh,
        pull(8, state="closed"),
        pull(5, merged="2026-01-06T15:00:00Z", state="closed"),
        pull(4, merged="2026-01-13T15:00:00Z", state="closed"),
    )
    assert forge.version_pr("main") == VersionPr(4, SHA, NEW, "merged")


@pytest.mark.parametrize("repo", ["stranger/repo", None])
def test_pr_of_a_fork_is_ignored(gh, forge, repo):
    record_pulls(gh, pull(repo=repo))
    assert forge.version_pr("main") is None


@pytest.mark.parametrize("login", ["person", "other[bot]", "my-app"])
def test_pr_of_another_author_is_ignored(gh, forge, login):
    record_pulls(gh, pull(login=login))
    assert forge.version_pr("main") is None


def test_no_pr(gh, forge):
    record_pulls(gh)
    assert forge.version_pr("main") is None


def test_version_comes_from_the_head_commit(gh, forge):
    record_pulls(gh, pull(), subject="chore(release): 2.5.0\n\nbody")
    pr = forge.version_pr("main")
    assert pr is not None and pr.version == NEW


@pytest.mark.parametrize("subject", ["fix: more", "chore(release): soon"])
def test_pr_with_another_head_commit_names_the_pr(gh, forge, subject):
    record_pulls(gh, pull(7), subject=subject)
    with pytest.raises(ForgeError, match=r"#7.*Close"):
        forge.version_pr("main")


def run(result, created, *, status="completed", branch="main", event="push"):
    return {
        "head_repository": {"full_name": "owner/repo"},
        "status": status,
        "conclusion": result,
        "created_at": created,
        "head_branch": branch,
        "event": event,
    }


def record_runs(gh, *runs):
    pages = [{"workflow_runs": [item]} for item in runs] or [{"workflow_runs": []}]
    gh.on("api", "repos/Owner/repo/actions/workflows/ci.yml/runs", out=pages)
    gh.on("api", "repos/Owner/repo/actions/runs", out=pages)


@pytest.mark.parametrize(
    ("runs", "want"),
    [
        ([], "none"),
        (
            [run("failure", "2026-01-06T10:00:00Z"), run("success", "2026-01-06T11:00:00Z")],
            "success",
        ),
        (
            [run("success", "2026-01-06T10:00:00Z"), run("failure", "2026-01-06T11:00:00Z")],
            "failure",
        ),
        ([run("cancelled", "2026-01-06T10:00:00Z")], "cancelled"),
        ([run("", "2026-01-06T10:00:00Z", status="in_progress")], "running"),
        ([run("", "2026-01-06T10:00:00Z", status="queued")], "running"),
    ],
)
def test_newest_run_decides(gh, forge, runs, want):
    record_runs(gh, *runs)
    assert forge.run_result("ci.yml", SHA, "main") == want
    argv = gh.argv("repos/Owner/repo/actions/workflows/ci.yml/runs")
    assert f"head_sha={SHA}" in argv and "--paginate" in argv


@pytest.mark.parametrize(
    ("push", "pull_request", "want"),
    [
        (run("failure", "1"), run("success", "2", event="pull_request"), "failure"),
        (run("", "1", status="queued"), run("success", "2", event="pull_request"), "running"),
        (run("success", "1"), run("skipped", "2", event="pull_request"), "success"),
        (run("success", "1"), run("success", "2", event="pull_request"), "success"),
    ],
)
def test_each_event_counts(gh, forge, push, pull_request, want):
    record_runs(gh, pull_request, push)
    assert forge.run_result("ci.yml", SHA, "main") == want


def test_run_by_hand_on_the_tag_repairs_a_failed_publish(gh, forge):
    runs = [
        run("failure", "1", branch="v2.5.0"),
        run("success", "2", branch="v2.5.0", event="workflow_dispatch"),
    ]
    record_runs(gh, *runs)
    assert forge.run_result("ci.yml", SHA, ref="v2.5.0") == "success"


def test_run_of_another_ref_does_not_count(gh, forge):
    record_runs(gh, run("success", "1", branch="continuous-release/main"))
    assert forge.run_result("ci.yml", SHA, "v2.5.0") == "none"
    assert forge.run_result("ci.yml", SHA, "continuous-release/main") == "success"


@pytest.mark.parametrize("source", [{"full_name": "stranger/repo"}, None])
def test_run_of_a_fork_does_not_count(gh, forge, source):
    """A stranger can open a pull request from a fork that holds the same commit."""
    stranger = {"head_repository": source, "event": "pull_request"}
    record_runs(gh, run("failure", "2", status="in_progress") | stranger, run("success", "1"))
    assert forge.run_result("ci.yml", SHA, "main") == "success"
    assert not forge.runs_active(SHA)


@pytest.mark.parametrize(("status", "want"), [("in_progress", True), ("completed", False)])
def test_active_runs_of_any_workflow(gh, forge, status, want):
    record_runs(gh, run("success", "1"), run("", "2", status=status, branch="other"))
    assert forge.runs_active(SHA) is want


def test_open_pr_sends_the_text_as_json(gh, forge):
    gh.on("api", "repos/Owner/repo/pulls", out={"number": 7, "head": {"sha": SHA}})
    assert forge.open_pr("main", NEW, "- `$(x)`") == VersionPr(7, SHA, NEW, "open")
    assert json.loads(gh.stdin[-1]) == {
        "title": "chore(release): 2.5.0",
        "head": "continuous-release/main",
        "base": "main",
        "body": "- `$(x)`",
    }


def test_long_text_is_cut_with_a_note(gh, forge):
    gh.on("api", "repos/Owner/repo/pulls", out={"number": 7, "head": {"sha": SHA}})
    forge.open_pr("main", NEW, "é" * 200_000)
    body = json.loads(gh.stdin[-1])["body"]
    assert len(body) < 65_536
    assert body.endswith("The rest is in CHANGELOG.md.")


@given(st.text())
def test_fit_keeps_short_text_and_bounds_long_text(text):
    long = text + "x" * BODY_LIMIT
    assert _fit(text) == text
    assert _fit(long[:BODY_LIMIT]) == long[:BODY_LIMIT]
    assert len(_fit(long)) <= BODY_LIMIT + len(_CUT_NOTE)


@given(st.builds(Version, *[st.integers(0, 9_999_999)] * 3), st.text())
def test_version_subject_is_read_back(version, body):
    assert subject_version(version_subject(version)) == version
    assert subject_version(f"{version_subject(version)}\n{body}") == version


@given(st.text())
def test_other_subject_has_no_version(text):
    assert subject_version(text) is None
    assert subject_version(f"chore(release): v{text}") is None


@pytest.mark.parametrize(
    "pushes",
    [
        [],
        [push(login="person")],
        [push(login=None)],
        [push(after="b" * 40), push(login="person")],
    ],
)
def test_head_that_the_app_did_not_push_is_refused(gh, forge, pushes):
    """Everyone with write access can push to the version branch, and the app merges it."""
    record_pulls(gh, pull(7), pushes=pushes)
    with pytest.raises(ForgeError, match=rf"#7.*my-app\[bot\].*{SHA}"):
        forge.version_pr("main")


def test_merged_pr_needs_no_push_entry(gh, forge):
    record_pulls(gh, pull(7, merged="2026-01-06T15:00:00Z", state="closed"), pushes=[])
    assert forge.version_pr("main") is not None


@pytest.mark.parametrize(("mergeable", "want"), [(True, False), (None, None), (False, True)])
def test_conflict(gh, forge, mergeable, want):
    gh.on("api", "repos/Owner/repo/pulls/7", out={"mergeable": mergeable})
    assert forge.has_conflict(VersionPr(7, SHA, NEW, "open")) is want


def test_close_deletes_the_branch(gh, forge):
    gh.on("pr", "close")
    forge.close_pr(VersionPr(7, SHA, NEW, "open"), "CI failed")
    argv = gh.argv("pr", "close")
    assert "--delete-branch" in argv and "7" in argv and "CI failed" in argv


def test_merge_names_the_head(gh, forge):
    gh.on("pr", "merge")
    assert forge.merge_pr(VersionPr(7, SHA, NEW, "open")) is True
    argv = gh.argv("pr", "merge")
    assert "--merge" in argv
    assert argv[argv.index("--match-head-commit") + 1] == SHA


@pytest.mark.parametrize(
    "error",
    [
        "X Pull request Owner/repo#7 (t) is not mergeable: the base branch policy prohibits the merge.",
        'GraphQL: Required status check "ci" is expected. (mergePullRequest)',
        "GraphQL: 2 of 3 required status checks are expected. (mergePullRequest)",
        "GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)",
    ],
)
def test_merge_waits_for_a_missing_check(gh, forge, error):
    gh.on("pr", "merge", error=error)
    assert forge.merge_pr(VersionPr(7, SHA, NEW, "open")) is False


def test_merge_conflict_is_an_error(gh, forge):
    gh.on("pr", "merge", error="not mergeable: the merge commit cannot be cleanly created.")
    with pytest.raises(CommandError, match="cleanly"):
        forge.merge_pr(VersionPr(7, SHA, NEW, "open"))


@pytest.mark.parametrize(("draft", "want"), [(True, "draft"), (False, "published")])
def test_release_state(gh, forge, draft, want):
    gh.on("release", "view", "v2.5.0", out={"isDraft": draft})
    assert forge.release_state(NEW) == want


def test_no_release(gh, forge):
    gh.on("release", "view", error="release not found")
    assert forge.release_state(NEW) == "none"


def test_release_state_does_not_hide_another_error(gh, forge):
    gh.on("release", "view", error="HTTP 502")
    with pytest.raises(CommandError, match="502"):
        forge.release_state(NEW)


def test_draft_release(gh, forge):
    gh.on("api", "repos/Owner/repo/releases")
    forge.draft_release(NEW, SHA, "notes")
    assert json.loads(gh.stdin[-1]) == {
        "tag_name": "v2.5.0",
        "target_commitish": SHA,
        "name": "v2.5.0",
        "body": "notes",
        "draft": True,
    }


@pytest.mark.parametrize("latest", [True, False])
def test_publish_release_sets_latest(gh, forge, latest):
    gh.on("release", "edit", "v2.5.0")
    forge.publish_release(NEW, latest)
    argv = gh.argv("release", "edit")
    assert "--draft=false" in argv
    assert f"--latest={str(latest).lower()}" in argv


def test_first_alert_creates_the_label_and_the_issue(gh, forge):
    gh.on("issue", "list", out=[{"number": 2, "title": "Release of release/2.4.x failed"}])
    gh.on("label", "create", "release-alert")
    gh.on("issue", "create")
    forge.raise_alert("main", "text")
    argv = gh.argv("issue", "create")
    assert argv[argv.index("--title") + 1] == "Release of main failed"
    assert argv[argv.index("--label") + 1] == "release-alert"
    assert gh.stdin[-1] == "text"


def test_alert_adds_to_the_open_issue(gh, forge):
    gh.on("issue", "list", out=[{"number": 3, "title": "Release of main failed"}])
    gh.on("issue", "comment", "3")
    forge.raise_alert("main", "again")
    assert gh.stdin[-1] == "again"
    assert forge.alert_open("main") and not forge.alert_open("release/2.4.x")


def test_clear_alert_closes_the_open_issue_only(gh, forge):
    gh.on("issue", "list", out=[{"number": 3, "title": "Release of main failed"}])
    gh.on("issue", "close", "3")
    forge.clear_alert("release/2.4.x")
    assert not [argv for argv in gh.calls if "close" in argv]
    forge.clear_alert("main")
    assert gh.argv("issue", "close", "3")


def test_gh_error_names_the_command_and_stderr(gh, forge):
    gh.on("api", "repos/Owner/repo/actions/workflows/ci.yml/runs", error="HTTP 502")
    with pytest.raises(CommandError, match=r"gh api .*ci\.yml/runs.*HTTP 502"):
        forge.run_result("ci.yml", SHA, "main")


def test_without_an_app_any_app_counts(gh):
    record_pulls(gh, pull(login="other[bot]"))
    assert GhForge("Owner/repo").version_pr("main") is not None


def test_without_an_app_a_person_does_not_count(gh):
    record_pulls(gh, pull(login="person"))
    assert GhForge("Owner/repo").version_pr("main") is None


@pytest.mark.parametrize("repo", ["repo", "a/b/c", "../x", "a/b?x", ""])
def test_bad_repo_name(repo):
    with pytest.raises(ForgeError, match="OWNER/NAME"):
        GhForge(repo)


def test_failure_and_cancellation_is_a_failure(gh, forge):
    record_runs(gh, run("failure", "1"), run("cancelled", "2", event="schedule"))
    assert forge.run_result("ci.yml", SHA, "main") == "failure"


@pytest.mark.parametrize(
    ("last", "want"),
    [
        ("Merge branch 'main' into continuous-release/main", VersionPr(7, SHA, NEW, "merged")),
        ("fix: by hand", VersionPr(7, SHA, NEW, "merged")),
    ],
)
def test_merged_pr_with_a_later_commit_keeps_its_version_commit(gh, forge, last, want):
    gh.on("api", "repos/Owner/repo/pulls", out=[pull(7, merged="2026-01-06", state="closed")])
    version = {"sha": SHA, "commit": {"message": "chore(release): 2.5.0"}}
    other = {"sha": "c" * 40, "commit": {"message": last}}
    gh.on("api", "repos/Owner/repo/pulls/7/commits", out=[[version], [other]])
    assert forge.version_pr("main") == want


def test_merged_pr_with_no_version_commit_gives_a_warning(gh, forge, capsys):
    record_pulls(gh, pull(7, merged="2026-01-06", state="closed"), subject="fix: by hand")
    assert forge.version_pr("main") is None
    text = capsys.readouterr().out
    assert text.startswith("::warning::") and "#7" in text and "plans again" in text


RUNS = st.lists(
    st.fixed_dictionaries(
        {
            "event": st.sampled_from(["push", "pull_request", "workflow_dispatch"]),
            "head_branch": st.sampled_from(["main", "other"]),
            "repo": st.sampled_from(["o/r", "fork/r"]),
            "status": st.sampled_from(["completed", "in_progress"]),
            "conclusion": st.sampled_from(["success", "failure", "cancelled", "skipped"]),
        }
    ),
    max_size=6,
)


def _model(runs):
    newest = {}
    for run in runs:
        ours = run["repo"] == "o/r" and run["head_branch"] == "main"
        if ours and run["conclusion"] != "skipped":
            newest["pull_request" if run["event"] == "pull_request" else "push"] = run
    if not newest:
        return "none"
    if any(run["status"] != "completed" for run in newest.values()):
        return "running"
    results = [run["conclusion"] for run in newest.values()]
    if "failure" in results:
        return "failure"
    return "cancelled" if "cancelled" in results else "success"


@given(RUNS)
def test_run_result_follows_the_model(runs):
    # The list order is the order of creation, and GitHub can return it in any order.
    items = [
        run
        | {
            "created_at": f"2026-01-01T00:00:{at:02}Z",
            "head_repository": {"full_name": run["repo"]},
        }
        for at, run in enumerate(runs)
    ]
    pages = [{"workflow_runs": items[::-1]}]
    with pytest.MonkeyPatch.context() as patch:
        fake = Gh()
        fake.on("api", out=pages)
        patch.setattr(subprocess, "run", fake)
        assert GhForge("o/r").run_result("ci.yml", SHA, "main") == _model(runs)
        assert f"head_sha={SHA}" in fake.calls[0]
