"""Argument validation shared across modules."""

from __future__ import annotations

import math

from parsefabric._json import check_text


def validated_identifier(name: str, value: object) -> str:
    """Return a non-empty Unicode identifier unchanged.

    Raises:
        ValueError: If the value is not a string, is empty, has surrounding
            whitespace or is not valid Unicode.
    """
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    if value != value.strip():
        raise ValueError(f"{name} must not have surrounding whitespace")
    return check_text(value, name)


def check_optional_identifiers(**identifiers: object) -> None:
    """Validate each named identifier when it is not ``None``."""
    for name, value in identifiers.items():
        if value is not None:
            validated_identifier(name, value)


def validated_timeout(name: str, value: object) -> float | None:
    """Return ``value`` as seconds if it is ``None`` or a positive finite number.

    Raises:
        ValueError: If ``value`` is anything else; the message names ``name``.
    """
    if value is None:
        return None
    if (
        not isinstance(value, int | float)
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a positive finite number or None")
    return float(value)
