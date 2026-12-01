"""Missing-data handling utilities.

This module contains pure, UI-independent helpers for handling
missing data (NA / NaN) in pandas DataFrames.

It provides:
- Generic fillna for arbitrary values
- Common statistical fill strategies (mean, median, mode)
- Conversion of empty or whitespace-only strings to NA
- Conversion of selected Excel error values (for example "#N/A") to NA

Design principles:
- Side-effect free: all functions return new DataFrames
- Explicit error handling
- No implicit dtype coercion beyond pandas defaults
- No UI dependencies
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pandas as pd

if TYPE_CHECKING:
    from collections.abc import Iterable


# =====================================================================
# Generic fill helpers
# =====================================================================
def fillna(
    df: pd.DataFrame,
    column: str,
    value: object,
) -> pd.DataFrame:
    """Fill missing values in a column with a given value.

    Args:
        df: Source DataFrame.
        column: Column to modify.
        value: Value used to fill missing entries.

    Returns:
        A new DataFrame with missing values filled.

    Raises:
        KeyError: If the column does not exist.
    """
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    new_df = df.copy()
    new_df[column] = new_df[column].fillna(cast("Any", value))

    return new_df


# =====================================================================
# Statistical fill strategies
# =====================================================================


def fillna_mean(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Fill missing values with the column mean.

    Intended for numeric columns only.

    Args:
        df: Source DataFrame.
        column: Column to modify.

    Returns:
        A new DataFrame with NA values replaced by the mean.

    Raises:
        KeyError: If the column does not exist.
    """
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    mean_value = df[column].mean()
    return fillna(df, column, mean_value)


def fillna_median(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Fill missing values with the column median.

    Intended for numeric columns only.

    Args:
        df: Source DataFrame.
        column: Column to modify.

    Returns:
        A new DataFrame with NA values replaced by the median.

    Raises:
        KeyError: If the column does not exist.
    """
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    median_value = df[column].median()
    return fillna(df, column, median_value)


def fillna_mode(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Fill NA values with the most frequent value (mode).

    If no mode exists (e.g. all values are NA), this function
    returns a copy of the original DataFrame unchanged.
    """
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    mode = df[column].mode()

    # No mode -> no-op
    if mode.empty:
        return df.copy()

    value = mode.iloc[0]
    return fillna(df, column, value)


# =====================================================================
# String-specific helpers
# =====================================================================


def replace_empty_with_nan(
    df: pd.DataFrame,
    column: str,
) -> pd.DataFrame:
    """Replace empty or whitespace-only strings with NA.

    This function treats:
        - "" (empty string)
        - strings containing only whitespace

    as missing values.

    Args:
        df: Source DataFrame.
        column: Column to modify.

    Returns:
        A new DataFrame with empty strings replaced by NA.

    Raises:
        KeyError: If the column does not exist.
    """
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    s = df[column].replace(r"^\s*$", cast("Any", pd.NA), regex=True)

    new_df = df.copy()
    new_df[column] = s

    return new_df


# =====================================================================
# Excel error values
# =====================================================================

# Excel loads error cells as their literal error text (for example "#N/A"),
# so they remain visible values until the user explicitly marks them missing.
EXCEL_ERROR_VALUES: tuple[str, ...] = (
    "#N/A",
    "#DIV/0!",
    "#VALUE!",
    "#REF!",
    "#NAME?",
    "#NUM!",
    "#NULL!",
    "#SPILL!",
    "#CALC!",
    "#GETTING_DATA",
    "#FIELD!",
    "#BLOCKED!",
    "#CONNECT!",
    "#BUSY!",
    "#UNKNOWN!",
    "#EXTERNAL!",
)


def _exact_text_match_mask(series: pd.Series, values: frozenset[str]) -> pd.Series:
    """Return a boolean mask for cells whose text exactly equals one of ``values``."""
    flags = [isinstance(value, str) and value in values for value in series.array]
    return pd.Series(flags, index=series.index, dtype=bool)


def count_excel_error_values(series: pd.Series) -> dict[str, int]:
    """Count exact Excel error values present in a series.

    Matching is exact and case-sensitive, and only text cells are considered.

    Args:
        series: Column values to inspect.

    Returns:
        Error value to occurrence count, in ``EXCEL_ERROR_VALUES`` order.
        Error values that do not occur are omitted.
    """
    counts = dict.fromkeys(EXCEL_ERROR_VALUES, 0)
    for value in series.array:
        if isinstance(value, str) and value in counts:
            counts[value] += 1
    return {value: count for value, count in counts.items() if count > 0}


def replace_values_with_missing(
    df: pd.DataFrame,
    column: str,
    values: Iterable[str],
) -> pd.DataFrame:
    """Replace exact text values in a column with missing values.

    Only text cells exactly equal (case-sensitive) to one of ``values`` are
    replaced. Other cells, the column dtype, row count, index and other
    columns are preserved. The missing marker is the column dtype's native one.

    Args:
        df: Source DataFrame.
        column: Column to modify.
        values: Exact text values to mark as missing.

    Returns:
        A new DataFrame with matching cells replaced by missing values.

    Raises:
        KeyError: If the column does not exist.
        ValueError: If no values are given.
    """
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    selected = frozenset(values)
    if not selected:
        msg = "At least one value must be selected."
        raise ValueError(msg)

    s = df[column]
    mask = _exact_text_match_mask(s, selected)

    new_df = df.copy()
    if mask.any():
        new_df[column] = s.mask(mask)

    return new_df
