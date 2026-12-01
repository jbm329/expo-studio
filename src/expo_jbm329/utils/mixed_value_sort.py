"""Stable positional ordering for columns containing both numbers and text."""

from __future__ import annotations

from numbers import Real
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd


def mixed_numeric_text_order(series: pd.Series, *, ascending: bool) -> list[int] | None:
    """Return row positions for a mixed numeric/text Series, or None otherwise.

    Numeric values are compared in their original numeric types, text values are
    compared lexically, and missing values remain last in either direction.
    Unsupported mixed object columns are left to their existing sort behavior.

    Args:
        series: Series to inspect without modifying it.
        ascending: Whether to put numbers before text and order each group forward.

    Returns:
        Stable positional ordering when the nonmissing values contain only
        real numbers and strings of both kinds; otherwise None.
    """
    values = series.to_numpy(copy=False)
    missing = series.isna().to_numpy(dtype=bool)
    numeric_positions: list[int] = []
    text_positions: list[int] = []

    for position, value in enumerate(values):
        if missing[position]:
            continue
        if isinstance(value, Real):
            numeric_positions.append(position)
        elif isinstance(value, str):
            text_positions.append(position)
        else:
            return None

    if not numeric_positions or not text_positions:
        return None

    nonmissing_positions = [*numeric_positions, *text_positions]
    try:
        nonmissing_positions.sort(
            key=lambda position: (
                0 if isinstance(values[position], Real) else 1,
                values[position] if isinstance(values[position], Real) else str(values[position]),
            ),
            reverse=not ascending,
        )
    except (TypeError, ValueError):
        return None

    return [*nonmissing_positions, *[position for position, is_missing in enumerate(missing) if is_missing]]
