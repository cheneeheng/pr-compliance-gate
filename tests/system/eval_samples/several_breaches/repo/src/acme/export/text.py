"""Text in the form the portal accepts: one line, plain ASCII, limited width."""

import re

from unidecode import unidecode

_SPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ELLIPSIS = "..."


def one_line(value: str) -> str:
    """Join lines and drop control characters."""
    return _SPACE.sub(" ", _CONTROL.sub(" ", value)).strip()


def shorten(value: str, width: int) -> str:
    """Cut at a word where there is one, and mark the cut."""
    if len(value) <= width:
        return value
    if width <= len(_ELLIPSIS):
        return value[:width]
    head = value[: width - len(_ELLIPSIS)]
    word_end = head.rfind(" ")
    if word_end > width // 2:
        head = head[:word_end]
    return head.rstrip(" ,;") + _ELLIPSIS


def portal_text(value: str, width: int) -> str:
    return shorten(unidecode(one_line(value)), width)


def initials(value: str) -> str:
    """The first letters of the first and the last word, for the portal's list view."""
    words = one_line(value).split(" ")
    if not words or not words[0]:
        return "?"
    letters = words[0][0] if len(words) == 1 else words[0][0] + words[-1][0]
    return unidecode(letters).upper()
