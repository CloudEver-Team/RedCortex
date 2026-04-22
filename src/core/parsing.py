"""Small parsing helpers shared by configuration and API handlers.

The project accepts several operator-friendly config forms: comma strings from environment
variables, YAML lists from ``config.yml``, and sometimes direct Python tuples in tests. These
helpers keep that coercion consistent and intentionally ignore invalid items instead of crashing
startup on a single typo.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def parse_int_tuple(value: Any) -> tuple[int, ...]:
    """Parse a comma string or iterable into a tuple of ints, ignoring invalid items."""
    if value is None:
        return ()
    if isinstance(value, str):
        items: Iterable[Any] = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        items = value
    else:
        return ()

    parsed: list[int] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        try:
            parsed.append(int(text))
        except ValueError:
            continue
    return tuple(parsed)


def parse_str_tuple(value: Any) -> tuple[str, ...]:
    """Parse a comma string or iterable into a tuple of non-empty strings."""
    if value is None:
        return ()
    if isinstance(value, str):
        items: Iterable[Any] = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        items = value
    else:
        return ()
    return tuple(text for item in items if (text := str(item).strip()))
