"""Data type conversion utilities.

This module contains pure, UI-independent helpers for converting
DataFrame columns between common semantic data types.

It provides:
- Conversion to nullable integer (Int64)
- Conversion to float64
- Conversion to datetime64[ns]
- Conversion to pandas nullable boolean dtype

Design principles:
- Side-effect free: all functions return new DataFrames
- Explicit error handling with clear exceptions
- Predictable pandas dtypes with NA support
- No UI dependencies
"""

from __future__ import annotations

import logging
import math
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal, cast

import numpy as np
import pandas as pd
import pandas.api.types as pdt
from pandas import CategoricalDtype

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger("applogger.service")


# =====================================================================
# Numeric conversions
# =====================================================================


def to_integer(
    df: pd.DataFrame,
    column: str,
    *,
    errors: Literal["raise", "coerce"] = "coerce",
) -> pd.DataFrame:
    """Convert a column to pandas nullable integer dtype (Int64).

    Non-parsable values become <NA> when errors="coerce".

    Args:
        df: Source DataFrame.
        column: Column to convert.
        errors: Error handling strategy.

    Returns:
        A new DataFrame with an Int64 column.

    Raises:
        KeyError: If the column does not exist.
        TypeError: If conversion fails and errors="raise".
    """
    logger.debug("to_integer: col='%s' errors=%s", column, errors)

    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    new_df = df.copy()

    try:
        new_df[column] = pd.to_numeric(df[column], errors=errors).astype("Int64")
    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        msg = f"Could not convert column '{column}' to Int64: {exc}"
        raise TypeError(msg) from exc

    return new_df


def to_float(
    df: pd.DataFrame,
    column: str,
    *,
    errors: Literal["raise", "coerce"] = "coerce",
) -> pd.DataFrame:
    """Convert a column to float64.

    Non-parsable values become NaN when errors="coerce".

    Args:
        df: Source DataFrame.
        column: Column to convert.
        errors: Error handling strategy.

    Returns:
        A new DataFrame with a float64 column.

    Raises:
        KeyError: If the column does not exist.
        TypeError: If conversion fails and errors="raise".
    """
    logger.debug("to_float: col='%s' errors=%s", column, errors)

    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    new_df = df.copy()

    try:
        new_df[column] = pd.to_numeric(
            df[column],
            errors=errors,
        ).astype("float64")
    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        msg = f"Could not convert column '{column}' to float64: {exc}"
        raise TypeError(msg) from exc

    return new_df


def to_numeric_series_strict(series: pd.Series, *, target: Literal["integer", "float"]) -> pd.Series:
    """Convert a numeric Series without silently discarding nonblank values.

    Blank text becomes missing. Integer conversion rejects fractions and values
    outside Int64; float conversion rejects overflow and integer precision loss.

    Args:
        series: Source values.
        target: Requested numeric representation.

    Returns:
        A nullable Int64 Series or a float64 Series, preserving the index and name.

    Raises:
        ValueError: If a nonblank value is invalid or cannot be represented safely.
    """
    blank_text = series.map(lambda value: isinstance(value, str) and not value.strip())
    normalized = series.mask(blank_text, pd.NA)
    missing = normalized.isna().to_numpy(dtype=bool)

    try:
        source_decimals = [
            None if is_missing else _to_decimal(value)
            for value, is_missing in zip(normalized.to_numpy(copy=False), missing, strict=True)
        ]
        parsed = pd.to_numeric(normalized, errors="raise")
    except (ArithmeticError, TypeError, ValueError):
        msg = "Values are invalid or cannot be represented safely."
        raise ValueError(msg) from None

    if target == "integer":
        integers: list[int | None] = []
        lower = np.iinfo(np.int64).min
        upper = np.iinfo(np.int64).max
        for value in source_decimals:
            if value is None:
                integers.append(None)
                continue
            if not value.is_finite() or value != value.to_integral_value():
                msg = "Values must be finite whole numbers."
                raise ValueError(msg)
            integer = int(value)
            if integer < lower or integer > upper:
                msg = "Values exceed the Int64 range."
                raise ValueError(msg)
            integers.append(integer)
        return pd.Series(pd.array(integers, dtype="Int64"), index=series.index, name=series.name)

    converted = parsed.astype("float64")
    for value, converted_value in zip(source_decimals, converted.to_numpy(copy=False), strict=True):
        if value is None:
            continue
        float_value = float(converted_value)
        if value.is_finite():
            if not math.isfinite(float_value):
                msg = "Values exceed the float64 range."
                raise ValueError(msg)
            if value == value.to_integral_value() and int(float_value) != int(value):
                msg = "Integer values cannot be represented exactly as float64."
                raise ValueError(msg)
        elif value.is_nan():
            msg = "NaN values cannot be represented as float64."
            raise ValueError(msg)
        elif value.is_infinite() and float(value) != float_value:
            msg = "Infinite values cannot be represented as float64."
            raise ValueError(msg)
    return converted


def _to_decimal(value: object) -> Decimal:
    """Parse a scalar value as Decimal for exact integer precision checks."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (bool, np.bool_)):
        return Decimal(int(value))

    text = value.strip() if isinstance(value, str) else str(value)
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        msg = "Value is not numeric."
        raise ValueError(msg) from None


def to_integer_strict(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Convert a column to Int64, rejecting nonnumeric, fractional and unsafe values."""
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    try:
        converted = to_numeric_series_strict(df[column], target="integer")
    except ValueError:
        msg = f"Could not safely convert column '{column}' to Int64; clean invalid or fractional values first."
        raise TypeError(msg) from None

    new_df = df.copy()
    new_df[column] = converted
    return new_df


def to_float_strict(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Convert a column to float64, rejecting invalid values and integer precision loss."""
    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    try:
        converted = to_numeric_series_strict(df[column], target="float")
    except ValueError:
        msg = f"Could not safely convert column '{column}' to float64; clean invalid values first."
        raise TypeError(msg) from None

    new_df = df.copy()
    new_df[column] = converted
    return new_df


def to_nullable_float_series(
    series: pd.Series,
    *,
    errors: Literal["raise", "coerce"] = "coerce",
) -> pd.Series:
    """Convert a Series to pandas nullable Float64 dtype.

    Args:
        series: Series to convert.
        errors: Error handling strategy for pd.to_numeric.

    Returns:
        Series converted to pandas nullable Float64 dtype.

    Raises:
        TypeError: If conversion fails and errors="raise".
    """
    try:
        numeric = pd.to_numeric(series, errors=errors)

        return numeric.astype("Float64")

    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        msg = f"Could not convert Series to Float64: {exc}"
        raise TypeError(msg) from exc


# =====================================================================
# Datetime conversion
# =====================================================================


def to_datetime(
    df: pd.DataFrame,
    column: str,
    *,
    fmt: str | None = None,
    dayfirst: bool = False,
    yearfirst: bool = False,
    errors: Literal["raise", "coerce", "ignore"] = "coerce",
    date_only: bool = False,
) -> pd.DataFrame:
    """Convert a column to pandas datetime64[ns].

    Args:
        df: Source DataFrame.
        column: Column to convert.
        fmt: Optional explicit datetime format.
        dayfirst: Interpret first field as day.
        yearfirst: Interpret first field as year.
        errors: Error handling strategy.
        date_only: Normalize time to 00:00:00.

    Returns:
        A new DataFrame with a datetime64[ns] column.

    Raises:
        KeyError: If the column does not exist.
        TypeError: If conversion fails and errors="raise".
    """
    logger.debug(
        "to_datetime: col='%s' fmt=%r dayfirst=%s yearfirst=%s errors=%s date_only=%s",
        column,
        fmt,
        dayfirst,
        yearfirst,
        errors,
        date_only,
    )

    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    new_df = df.copy()
    series = new_df[column]

    try:
        if pdt.is_datetime64_any_dtype(series):
            out: pd.Series = series
        elif fmt is not None:
            # When format is provided, pandas typing does NOT allow errors="ignore"
            errors_fmt = cast("Literal['raise', 'coerce']", errors)

            out = cast(
                "pd.Series",
                pd.to_datetime(
                    series,
                    format=fmt,
                    errors=errors_fmt,
                ),
            )
        else:
            # For Series input, pandas typing does not allow errors="ignore"
            errors_series = cast("Literal['raise', 'coerce']", errors)

            out = cast(
                "pd.Series",
                pd.to_datetime(
                    series,
                    errors=errors_series,
                    dayfirst=dayfirst,
                    yearfirst=yearfirst,
                ),
            )

        if date_only:
            out = out.dt.normalize()

        new_df[column] = out

    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        logger.exception("to_datetime failed col='%s'", column)
        msg = f"Could not convert column '{column}' to datetime64[ns]: {exc}"
        raise TypeError(msg) from exc

    return new_df


# =====================================================================
# Boolean conversion
# =====================================================================


def to_boolean(
    df: pd.DataFrame,
    column: str,
    *,
    true_values: Iterable[str] | None = None,
    false_values: Iterable[str] | None = None,
    errors: Literal["raise", "coerce"] = "coerce",
) -> pd.DataFrame:
    """Convert a column to pandas nullable boolean dtype ("boolean").

    String matching is case-insensitive.

    Args:
        df: Source DataFrame.
        column: Column to convert.
        true_values: Strings mapping to True.
        false_values: Strings mapping to False.
        errors: Error handling strategy.

    Returns:
        A new DataFrame with a boolean column.

    Raises:
        KeyError: If the column does not exist.
        ValueError: If unrecognized values are found and errors="raise".
    """
    logger.debug(
        "to_boolean: col='%s' true_values=%s false_values=%s errors=%s",
        column,
        true_values,
        false_values,
        errors,
    )

    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    s = df[column]
    new_df = df.copy()

    # --------------------------------------------------
    # Numeric path: 0 / 1 / NA
    # --------------------------------------------------
    if pdt.is_numeric_dtype(s):
        try:
            x = pd.to_numeric(s, errors="raise")
            mapped = x.map({0: False, 1: True})
            new_df[column] = mapped.astype("boolean")
        except (
            AttributeError,
            ConnectionError,
            FileNotFoundError,
            IndexError,
            KeyError,
            LookupError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            if errors == "raise":
                msg = f"Could not convert numeric column '{column}' to boolean"
                raise ValueError(msg) from exc
            # fall through to NA
        else:
            return new_df

    # --------------------------------------------------
    # String path
    # --------------------------------------------------
    s_str = s.astype("string").str.lower()

    true_set = {"true", "1", "yes", "y", "ja"} if true_values is None else {v.lower() for v in true_values}
    false_set = {"false", "0", "no", "n", "nej"} if false_values is None else {v.lower() for v in false_values}

    result = pd.Series(pd.NA, index=s.index, dtype="boolean")

    mask_true = s_str.isin(true_set)
    mask_false = s_str.isin(false_set)

    result[mask_true] = True
    result[mask_false] = False

    mask_unmatched = ~(mask_true | mask_false)

    if bool(mask_unmatched.any(skipna=True)) and errors == "raise":
        bad = s[mask_unmatched].unique()
        msg = f"Unrecognized boolean values: {bad}"
        raise ValueError(msg)

    new_df[column] = result
    return new_df


# =====================================================================
# String & categorical conversions
# =====================================================================


def to_string(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Cast a column to pandas StringDtype.

    Args:
        df: Source DataFrame.
        column: Column to cast.

    Returns:
        A new DataFrame with StringDtype column.

    Raises:
        KeyError: If the column does not exist.
    """
    logger.debug("to_string: col='%s'", column)

    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    new_df = df.copy()
    new_df[column] = new_df[column].astype("string")

    return new_df


def to_category(
    df: pd.DataFrame,
    column: str,
    *,
    order: Literal["alpha", "freq", "preserve"] = "alpha",
    ordered: bool = False,
    strict: bool = True,
) -> pd.DataFrame:
    """Convert a column to pandas CategoricalDtype.

    Args:
        df: Source DataFrame.
        column: Column to convert.
        order: Category ordering strategy.
            - "alpha": alphabetical order
            - "freq": descending frequency
            - "preserve": first appearance order
        ordered: Whether the categorical is ordered.
        strict: If True, categories are limited to observed values.

    Returns:
        A new DataFrame with a categorical column.

    Raises:
        KeyError: If the column does not exist.
        ValueError: If order is invalid.
    """
    logger.debug(
        "to_category: col='%s' order=%s ordered=%s strict=%s",
        column,
        order,
        ordered,
        strict,
    )

    if column not in df.columns:
        msg = f"Column '{column}' not found."
        raise KeyError(msg)

    s = df[column].astype("string")
    non_null = s.dropna()

    if order == "alpha":
        categories = sorted(pd.unique(non_null))
    elif order == "freq":
        categories = non_null.value_counts().index.tolist()
    elif order == "preserve":
        categories = list(pd.unique(non_null))
    else:
        msg = "order must be one of: 'alpha' | 'freq' | 'preserve'"
        raise ValueError(msg)

    dtype = CategoricalDtype(categories=categories, ordered=ordered)

    cat = pd.Categorical(s, dtype=dtype) if strict else pd.Categorical(s, categories=categories, ordered=ordered)

    new_df = df.copy()
    new_df[column] = pd.Series(cat, index=s.index, name=s.name)

    return new_df
