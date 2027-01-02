import json
from datetime import date

import pytest

from continuous_release.history import LtsMark
from continuous_release.plan import (
    BranchPlan,
    BranchState,
    Cut,
    plan_lts,
    plan_main,
    support_end,
    to_json,
)
from continuous_release.report import plan_markdown
from continuous_release.versions import Version

V = Version.parse
TUE = date(2026, 4, 7)
MARK = LtsMark((2, 4), TUE, "quarter")


def main(last, following, marks=(), today=TUE, asked=None):
    state = BranchState("main", last and V(last), following and V(following))
    return plan_main(state, list(marks), today, asked and V(asked))


def lts(last, following, mark=MARK, today=TUE):
    state = BranchState("release/2.4.x", last and V(last), following and V(following))
    return plan_lts(state, mark, today, 6)


def test_first_run_of_a_quarter_cuts_the_released_minor():
    plan = main("2.4.1", "2.4.2")
    assert plan.cut == Cut((2, 4), V("2.4.1"), "quarter")
    assert plan.version == V("2.5.0")


def test_quarterly_cut_happens_with_nothing_to_release():
    plan = main("2.4.1", None)
    assert plan.cut == Cut((2, 4), V("2.4.1"), "quarter")
    assert plan.version is None


@pytest.mark.parametrize("today", [date(2026, 6, 30), date(2026, 4, 1)])
def test_second_run_of_a_quarter_does_not_cut(today):
    plan = main("2.5.0", "2.5.1", [MARK], today)
    assert (plan.cut, plan.version) == (None, V("2.5.1"))


@pytest.mark.parametrize("today", [date(2026, 7, 1), date(2027, 4, 7)])
def test_mark_of_another_quarter_does_not_stop_the_cut(today):
    assert main("2.5.0", "2.5.1", [MARK], today).cut == Cut((2, 5), V("2.5.0"), "quarter")


def test_line_with_a_mark_is_not_cut_again():
    plan = main("2.4.1", "2.4.2", [MARK], date(2026, 7, 7))
    assert (plan.cut, plan.version) == (None, V("2.5.0"))


def test_major_cuts_the_old_line_when_the_quarter_already_has_one():
    plan = main("2.9.0", "3.0.0", [MARK], date(2026, 5, 5))
    assert (plan.cut, plan.version) == (Cut((2, 9), V("2.9.0"), "major"), V("3.0.0"))


def test_major_with_a_marked_line_makes_no_cut():
    plan = main("2.4.1", "3.0.0", [MARK], date(2026, 5, 5))
    assert (plan.cut, plan.version) == (None, V("3.0.0"))


def test_major_in_the_first_run_of_a_quarter_makes_one_quarterly_cut():
    plan = main("2.9.0", "3.0.0")
    assert (plan.cut, plan.version) == (Cut((2, 9), V("2.9.0"), "quarter"), V("3.0.0"))


def test_major_cut_does_not_use_up_the_quarter():
    marks = [LtsMark((2, 9), TUE, "major")]
    plan = main("3.0.0", None, marks, date(2026, 4, 14))
    assert plan.cut == Cut((3, 0), V("3.0.0"), "quarter")


def test_no_release_yet_gives_a_notice_and_no_failure():
    plan = main(None, None)
    assert plan.version is None and plan.refused is None and plan.cut is None
    assert plan.notice is not None and "0.1.0" in plan.notice


def test_asked_version_makes_the_first_release():
    plan = main(None, None, asked="0.1.0")
    assert (plan.version, plan.notice, plan.refused) == (V("0.1.0"), None, None)


@pytest.mark.parametrize(
    ("following", "asked", "want"), [("0.5.0", None, "0.5.0"), ("0.4.1", "1.0.0", "1.0.0")]
)
def test_no_cut_before_1_0(following, asked, want):
    plan = main("0.4.0", following, asked=asked)
    assert (plan.cut, plan.version) == (None, V(want))


@pytest.mark.parametrize("asked", ["2.4.1", "2.4.0"])
def test_asked_version_must_be_higher(asked):
    plan = main("2.4.1", "2.4.2", asked=asked)
    assert plan.version is None and plan.cut is None
    assert plan.refused is not None and asked in plan.refused and "2.4.1" in plan.refused


@pytest.mark.parametrize("marks", [[], [MARK]])
def test_asked_patch_of_an_lts_line_is_refused(marks):
    plan = main("2.4.1", "2.4.2", marks, asked="2.4.2")
    assert plan.version is None and plan.cut is None
    assert plan.refused is not None and "2.5.0" in plan.refused


def test_asked_version_wins_over_the_history():
    assert main("2.5.0", "2.5.1", [MARK], asked="2.7.0").version == V("2.7.0")


def test_asked_version_needs_no_releasing_commit():
    assert main("2.5.0", None, [MARK], asked="2.5.1").version == V("2.5.1")


def test_lts_releases_a_patch():
    want = BranchPlan("release/2.4.x", V("2.4.1"), V("2.4.2"), end=date(2026, 10, 7))
    assert lts("2.4.1", "2.4.2") == want


@pytest.mark.parametrize("following", ["2.5.0", "3.0.0"])
def test_lts_refuses_more_than_a_patch(following):
    plan = lts("2.4.1", following)
    assert plan.version is None
    assert plan.refused is not None
    assert "release/2.4.x" in plan.refused and following in plan.refused


def test_lts_with_no_mark_is_refused():
    plan = lts("2.4.1", None, mark=None)
    assert plan.refused is not None and "lts/2.4" in plan.refused
    assert not plan.ends


@pytest.mark.parametrize("last", [None, "2.5.0"])
def test_lts_without_a_release_of_its_line_is_refused(last):
    plan = lts(last, None)
    assert plan.refused is not None and "2.4" in plan.refused


@pytest.mark.parametrize(("today", "ends"), [(date(2026, 10, 6), False), (date(2026, 10, 7), True)])
def test_lts_ends_from_the_support_end(today, ends):
    plan = lts("2.4.1", "2.4.2", today=today)
    assert (plan.ends, plan.version) == (ends, V("2.4.2"))


@pytest.mark.parametrize(
    ("cut", "end"),
    [
        (date(2026, 8, 31), date(2027, 2, 28)),
        (date(2027, 8, 31), date(2028, 2, 29)),
        (date(2026, 4, 7), date(2026, 10, 7)),
        (date(2026, 6, 30), date(2026, 12, 30)),
    ],
)
def test_support_end(cut, end):
    assert support_end(cut, 6) == end


def test_json_holds_each_field():
    text = to_json([main("2.4.1", "2.4.2"), lts("2.4.1", None, mark=None)])
    first, second = json.loads(text)["plans"]
    assert first == {
        "branch": "main",
        "last": "2.4.1",
        "version": "2.5.0",
        "cut": {"line": "2.4", "at": "2.4.1", "reason": "quarter"},
        "ends": False,
        "refused": None,
        "notice": None,
        "unfinished": False,
        "end": None,
        "commits": None,
        "work": True,
    }
    assert second["cut"] is None and "lts/2.4" in second["refused"]


def test_json_that_breaks_the_schema_is_not_returned():
    with pytest.raises(ValueError, match=r"plan\.schema\.json.*branch"):
        to_json([BranchPlan("", None, None)])


def test_table_cell_has_no_line_break():
    plan = BranchPlan("main", None, None, refused="git failed:\nfatal: a | b\n")
    row = plan_markdown([plan], {}).splitlines()[-1]
    assert row == "| `main` | none | none | Refused: git failed: fatal: a \\| b |"


def test_lts_plan_gives_its_end_date():
    mark = LtsMark((2, 4), date(2026, 8, 31), "quarter")
    assert lts("2.4.1", None, mark=mark, today=date(2026, 9, 1)).end == date(2027, 2, 28)


def test_refused_lts_plan_keeps_its_end_date():
    assert lts("2.4.1", "2.5.0").end == date(2026, 10, 7)


def test_main_plan_has_no_end_date():
    assert main("2.4.1", "2.4.2").end is None


def test_a_branch_that_cannot_be_planned_gives_no_count_and_no_end():
    data = json.loads(to_json([BranchPlan("release/2.4.x", None, None, refused="broken")]))
    assert (data["plans"][0]["commits"], data["plans"][0]["end"]) == (None, None)
