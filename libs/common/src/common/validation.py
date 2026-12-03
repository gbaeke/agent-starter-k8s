"""Input validation at the boundary: bounds and sanitization (CODING_RULES.md §4)."""

import re
import unicodedata
import uuid

from common.errors import InvalidInput

MAX_MESSAGE_CHARS = 4000  # one chat message, enforced by the BFF and by the agent

# Control and invisible formatting characters; tab, newline and carriage return are handled separately.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_WHITESPACE = re.compile(r"\s+")


def clean_text(value: object, *, field: str, max_len: int, min_len: int = 1, multiline: bool = True) -> str:
    """Normalize, strip control characters and check the length of a text input."""
    if not isinstance(value, str):
        raise InvalidInput(f"{field} must be text.")
    text = _CONTROL.sub("", unicodedata.normalize("NFC", value))
    text = text.replace("\r\n", "\n").strip() if multiline else _WHITESPACE.sub(" ", text).strip()
    if len(text) < min_len:
        raise InvalidInput(f"{field} is empty." if min_len == 1 else f"{field} needs at least {min_len} characters.")
    if len(text) > max_len:
        raise InvalidInput(f"{field} is too long ({len(text)} characters; the maximum is {max_len}).")
    return text


def bounded_int(value: object, *, field: str, lo: int, hi: int) -> int:
    """An integer between lo and hi, inclusive."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidInput(f"{field} must be a whole number.")
    if not lo <= value <= hi:
        raise InvalidInput(f"{field} must be between {lo} and {hi} (got {value}).")
    return value


def parse_uuid(value: object, *, field: str) -> str:
    """A UUID in canonical form."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise InvalidInput(f"{field} is not a valid id.") from None
