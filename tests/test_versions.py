import pytest
from hypothesis import given
from hypothesis import strategies as st

from continuous_release.versions import Version

numbers = st.integers(min_value=0, max_value=9_999_999)


@pytest.mark.parametrize(
    "text",
    ["v2.4", "2.4.1-rc1", "v02.4.1", "2.04.1", "lts/2.4", "v2.4.1\n", "", "v٢.4.1", "1.2.12345678"],
)
def test_parse_refuses(text):
    with pytest.raises(ValueError, match="X.Y.Z"):
        Version.parse(text)


@given(numbers, numbers, numbers)
def test_parse_reads_what_tag_and_str_write(major, minor, patch):
    version = Version(major, minor, patch)
    assert Version.parse(version.tag) == version
    assert Version.parse(str(version)) == version


def test_order_is_numeric():
    assert Version.parse("v2.10.0") > Version.parse("v2.9.9")


def test_tag_line_and_text():
    version = Version(2, 4, 1)
    assert (version.tag, version.line, str(version)) == ("v2.4.1", (2, 4), "2.4.1")
