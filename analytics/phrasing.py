"""Number formats for sentences built in Python (pre-trade read). ASCII minus throughout."""

from __future__ import annotations


def pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


def signed_pct(value: float, digits: int = 1) -> str:
    shown = round(value * 100, digits)
    return f"{shown:+.{digits}f}%" if shown else f"{0:.{digits}f}%"


def times(value: float, digits: int = 1) -> str:
    # `or 0.0` turns a rounded -0.0 (tiny net cash) into 0.0.
    return f"{round(value, digits) or 0.0:.{digits}f}x"


def usd(value: float) -> str:
    sign, size = ("-" if value < 0 else ""), abs(value)
    for unit, scale in (("T", 1e12), ("B", 1e9), ("M", 1e6)):
        if size >= scale:
            return f"{sign}${size / scale:.{2 if unit == 'T' else 1 if unit == 'B' else 0}f}{unit}"
    return f"{sign}${size:.0f}"


def bp(value: float) -> str:
    """A fraction as signed basis points: 0.012 -> +120bp."""
    return f"{value * 10_000:+.0f}bp"


def ordinal(value: float) -> str:
    number = int(round(value))
    if 10 <= number % 100 <= 20:
        return f"{number}th"
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th') }"
