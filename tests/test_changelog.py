from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from continuous_release.changelog import extract, insert, remove
from continuous_release.versions import Version

DAY = date(2026, 4, 7)
NEW = Version(2, 5, 0)
OLD = """# Changelog

All notable changes are here.

## [2.4.1](https://example.com/compare) (2026-01-06)

* by hand

```sh
echo "code"
```

## 2.4.0

First.

[2.4.1]: https://example.com
"""

texts = st.text().filter(lambda text: not any(li.startswith("## ") for li in text.split("\n")))


@given(texts, st.sampled_from(["", "# Changelog\n", OLD]))
def test_insert_then_extract_gives_the_changes(changes, before):
    assert extract(insert(before, NEW, DAY, changes), NEW) == changes.strip()


@given(texts, texts)
def test_insert_twice_keeps_one_section(first, second):
    once = insert(OLD, NEW, DAY, second)
    assert insert(insert(OLD, NEW, DAY, first), NEW, DAY, second) == once
    assert once.count("## [2.5.0]") == 1 + second.count("## [2.5.0]")


def test_insert_into_an_empty_file_writes_the_title():
    text = insert("", NEW, DAY, "### Added\n\n- x")
    assert text == "# Changelog\n\n## [2.5.0] - 2026-04-07\n\n### Added\n\n- x\n"


def test_newest_section_is_first_and_old_hand_written_sections_stay_unchanged():
    text = insert(OLD, NEW, DAY, "- x")
    title, rest = OLD.split("## [2.4.1]")
    assert text == f"{title}## [2.5.0] - 2026-04-07\n\n- x\n\n## [2.4.1]{rest}"


def test_unreleased_section_stays_first():
    text = insert("# Changelog\n\n## [Unreleased]\n\n- soon\n\n## 2.4.0\n", NEW, DAY, "- x")
    order = [line for line in text.splitlines() if line.startswith("## ")]
    assert order == ["## [Unreleased]", "## [2.5.0] - 2026-04-07", "## 2.4.0"]


def test_only_an_unreleased_section():
    text = insert("# Changelog\n\n## [Unreleased]", NEW, DAY, "- x")
    assert text == "# Changelog\n\n## [Unreleased]\n\n## [2.5.0] - 2026-04-07\n\n- x\n"


def test_empty_changes():
    text = insert("", NEW, DAY, "")
    assert text == "# Changelog\n\n## [2.5.0] - 2026-04-07\n"
    assert extract(text, NEW) == ""


@pytest.mark.parametrize(
    ("version", "body"), [("2.4.1", '* by hand\n\n```sh\necho "code"\n```'), ("2.4.0", "First.")]
)
def test_extract_reads_a_hand_written_section(version, body):
    assert extract(OLD, Version.parse(version)).startswith(body)


def test_extract_of_a_missing_section():
    with pytest.raises(KeyError, match=r"2\.4\.10"):
        extract(OLD.replace("2.4.1", "2.4.100"), Version(2, 4, 10))


@given(texts, st.sampled_from(["", "# Changelog\n", OLD]))
def test_remove_takes_back_an_insert(changes, before):
    start = before or "# Changelog\n"
    assert remove(insert(before, NEW, DAY, changes), NEW).rstrip("\n") == start.rstrip("\n")


def test_remove_of_a_missing_section_changes_nothing():
    assert remove(OLD, NEW) == OLD
