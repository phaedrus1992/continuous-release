"""A model of a project that gets random commits and one planned run after another."""

from collections import Counter
from datetime import date, timedelta

from hypothesis import given
from hypothesis import strategies as st

from continuous_release.history import LtsMark
from continuous_release.plan import BranchState, plan_lts, plan_main
from continuous_release.versions import Version

commits = st.sets(st.sampled_from(["fix", "feat", "breaking", "docs"]))
lts_commits = st.sets(st.sampled_from(["fix", "docs"]))
week = st.tuples(st.integers(1, 9), commits, st.lists(lts_commits, min_size=8, max_size=8))
starts = st.sampled_from([Version(0, 3, 0), Version(1, 0, 0), Version(2, 4, 1)])
runs = st.tuples(starts, st.lists(week, max_size=30))


def bump(last, kinds):
    if "breaking" in kinds and last.major > 0:
        return Version(last.major + 1, 0, 0)
    if kinds & {"breaking", "feat"}:
        return Version(last.major, last.minor + 1, 0)
    return Version(last.major, last.minor, last.patch + 1) if "fix" in kinds else None


def play(runs):
    """Apply each plan, and return the plans with their dates and the released versions."""
    last, weeks = runs
    heads, marks, plans, released = {"main": last}, [], [], [("main", last)]
    today = date(2026, 1, 6)
    for gap, main_kinds, lts_kinds in weeks:
        today += timedelta(weeks=gap)
        branches = [name for name in heads if name != "main"]
        state = BranchState("main", heads["main"], bump(heads["main"], main_kinds))
        todo = [plan_main(state, list(marks), today, None)]
        for name, kinds in zip(branches, lts_kinds, strict=False):
            mark = next(
                mark for mark in marks if name == f"release/{mark.line[0]}.{mark.line[1]}.x"
            )
            state = BranchState(name, heads[name], bump(heads[name], kinds))
            todo.append(plan_lts(state, mark, today, 6))
        for plan in todo:
            assert plan.refused is None
            plans.append((today, plan))
            if plan.cut is not None:
                line = plan.cut.line
                marks.append(LtsMark(line, today, plan.cut.reason))
                heads[f"release/{line[0]}.{line[1]}.x"] = plan.cut.at
            if plan.version is not None:
                heads[plan.branch] = plan.version
                released.append((plan.branch, plan.version))
            if plan.ends:
                del heads[plan.branch]
    return plans, released


@given(runs)
def test_no_version_is_released_twice(runs):
    _, released = play(runs)
    assert max(Counter(version for _, version in released).values()) == 1


@given(runs)
def test_versions_on_one_branch_only_rise(runs):
    _, released = play(runs)
    for branch in {name for name, _ in released}:
        versions = [version for name, version in released if name == branch]
        assert versions == sorted(set(versions))


@given(runs)
def test_each_quarter_from_1_0_has_at_most_one_quarter_cut(runs):
    plans, _ = play(runs)
    cuts = [(day, plan.cut) for day, plan in plans if plan.cut is not None]
    quarters = Counter((day.year, (day.month - 1) // 3) for day, c in cuts if c.reason == "quarter")
    assert all(count == 1 for count in quarters.values())
    assert all(cut.at.major >= 1 for _, cut in cuts)
    assert len({cut.line for _, cut in cuts}) == len(cuts)


@given(runs)
def test_same_input_gives_the_same_plan(runs):
    assert play(runs) == play(runs)
