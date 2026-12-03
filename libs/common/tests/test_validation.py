import pytest

from common.errors import InvalidInput
from common.validation import bounded_int, clean_text, parse_uuid


def test_clean_text_strips_control_and_trims():
    assert clean_text("  hi\x00 there\u200b \n", field="Message", max_len=50) == "hi there"


def test_clean_text_single_line_collapses_whitespace():
    assert clean_text("New\n  York\t", field="Location", max_len=50, multiline=False) == "New York"


def test_clean_text_normalizes_unicode():
    assert clean_text("Zürich", field="Location", max_len=50) == "Zürich"


@pytest.mark.parametrize("value", ["", "   ", "\x00\x01"])
def test_clean_text_rejects_empty(value):
    with pytest.raises(InvalidInput, match="Message is empty"):
        clean_text(value, field="Message", max_len=10)


def test_clean_text_rejects_too_long():
    with pytest.raises(InvalidInput, match="maximum is 3"):
        clean_text("abcd", field="Message", max_len=3)


def test_clean_text_rejects_non_text():
    with pytest.raises(InvalidInput, match="must be text"):
        clean_text(42, field="Message", max_len=3)


@pytest.mark.parametrize("value", [0, 8, True, "3", 2.0])
def test_bounded_int_rejects(value):
    with pytest.raises(InvalidInput):
        bounded_int(value, field="Days", lo=1, hi=7)


def test_bounded_int_accepts_edges():
    assert bounded_int(1, field="Days", lo=1, hi=7) == 1
    assert bounded_int(7, field="Days", lo=1, hi=7) == 7


def test_parse_uuid():
    assert parse_uuid("6F9619FF-8B86-D011-B42D-00C04FC964FF", field="id") == "6f9619ff-8b86-d011-b42d-00c04fc964ff"
    with pytest.raises(InvalidInput, match="not a valid id"):
        parse_uuid("../etc/passwd", field="Chat id")
