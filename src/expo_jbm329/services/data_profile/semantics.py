"""Semantic interpretation of data.

This module answers the question:
    "What does this column look like semantically?"

It MUST NOT:
- contain UI logic
- contain menu logic
- perform data mutation
"""

from __future__ import annotations

import datetime as _dt
import warnings
from dataclasses import dataclass
from numbers import Real
from typing import Literal

import pandas as pd

from expo_jbm329.services.data_operations.convert import to_numeric_series_strict
from expo_jbm329.services.data_operations.dtypes import classify_series_dtype

errors: Literal["raise", "coerce"] = "coerce"

MIN_YEAR_VALUE = 1800
MAX_YEAR_VALUE = 2200
DATETIME_SUCCESS_RATIO = 0.9


@dataclass(frozen=True)
class SeriesSemantics:
    """Semantic interpretation of a pandas Series.

    This describes *what the data looks like*, not how it is stored
    and not how it should be displayed.
    """

    semantic_dtype: str

    # Numeric semantics
    is_integer_like: bool = False
    is_year_like: bool = False

    # Datetime semantics
    has_time_component: bool = False
    is_date_only: bool = False

    # Text semantics
    cardinality_ratio: float | None = None
    can_clean_text_values: bool = False

    # Sample size (non-null)
    sample_size: int | None = None

    #  convertibility (pure analysis results)
    can_be_int: bool = False
    can_be_float: bool = False
    can_be_datetime: bool = False
    can_be_bool: bool = False


def infer_series_semantics(s: pd.Series) -> SeriesSemantics:
    """Infer semantic properties of a pandas Series.

    This function MUST:
    - never mutate data
    - never convert dtype
    - be deterministic
    - be safe for large Series
    """
    semantic_dtype = classify_series_dtype(s)
    can_clean_text_values = _can_clean_text_values(s, semantic_dtype)
    can_be_int = False
    can_be_float = False
    can_be_datetime = False
    can_be_bool = False

    non_null = s.dropna()
    sample_size = len(non_null)
    x_num: pd.Series | None = None
    x_int: pd.Series | None = None

    if non_null.empty:
        # No semantic inference possible without non-null values
        return SeriesSemantics(
            semantic_dtype=semantic_dtype,
            can_clean_text_values=can_clean_text_values,
        )

    # --------------------------------------------------------------
    # Shared parsing
    # --------------------------------------------------------------

    try:
        x_num = to_numeric_series_strict(non_null, target="float")
        can_be_float = True
    except ValueError:
        pass

    try:
        x_int = to_numeric_series_strict(non_null, target="integer")
        can_be_int = True
    except ValueError:
        pass

    # ------------------------------------------------------------------
    # Numeric semantics
    # ------------------------------------------------------------------
    is_integer_like = False
    is_year_like = False

    # Is it a year?

    if x_num is not None:
        numeric_values = x_num.dropna()
        is_integer_like = bool(not numeric_values.empty and (numeric_values % 1 == 0).all())
    elif x_int is not None:
        is_integer_like = not x_int.dropna().empty

    if can_be_int and x_int is not None:
        integer_values = x_int.dropna()
        if not integer_values.empty:
            xmin = int(integer_values.min())
            xmax = int(integer_values.max())
            is_year_like = MIN_YEAR_VALUE <= xmin <= MAX_YEAR_VALUE and MIN_YEAR_VALUE <= xmax <= MAX_YEAR_VALUE

    # ------------------------------------------------------------------
    # Datetime semantics
    # ------------------------------------------------------------------
    has_time_component = False
    is_date_only = False

    if semantic_dtype == "datetime":
        x = pd.to_datetime(non_null, errors=errors)

        if not x.empty:
            times = x.dt.time
            has_time_component = bool((times != _dt.time(0, 0, 0)).any())
            # date-only means all times are exactly midnight
            is_date_only = not has_time_component

    # Numeric values are not date candidates: pandas otherwise interprets them
    # as offsets from its timestamp origin.
    if semantic_dtype == "datetime" or not _contains_numeric_values(non_null):
        try:
            with warnings.catch_warnings(record=False):
                warnings.simplefilter("ignore", UserWarning)

                sample = non_null.iloc[: min(100, sample_size)]
                parsed = pd.to_datetime(sample, errors=errors)
                success_ratio = parsed.notna().mean()

                can_be_datetime = bool(success_ratio > DATETIME_SUCCESS_RATIO)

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
        ):
            pass

    # ------------------------------------------------------------------
    # Bool semantics
    # ------------------------------------------------------------------

    # Can be bool?
    try:
        # Try string interpretation
        lowered = non_null.astype(str).str.lower()
        if lowered.isin({"true", "false", "0", "1", "yes", "no"}).all():
            can_be_bool = True
        elif x_num is not None:
            can_be_bool = bool(x_num.isin({0, 1}).all())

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
    ):
        pass

    # ------------------------------------------------------------------
    # Text semantics
    # ------------------------------------------------------------------
    cardinality_ratio: float | None = None

    if semantic_dtype in ("string", "category") and can_clean_text_values:
        cardinality_ratio = non_null.nunique() / sample_size

    return SeriesSemantics(
        semantic_dtype=semantic_dtype,
        # Numeric
        is_integer_like=is_integer_like,
        is_year_like=is_year_like,
        # Datetime
        has_time_component=has_time_component,
        is_date_only=is_date_only,
        # Text
        cardinality_ratio=cardinality_ratio,
        can_clean_text_values=can_clean_text_values,
        sample_size=sample_size,
        # Convertibility
        can_be_int=can_be_int,
        can_be_float=can_be_float,
        can_be_datetime=can_be_datetime,
        can_be_bool=can_be_bool,
    )


def _can_clean_text_values(series: pd.Series, semantic_dtype: str) -> bool:
    """Check all values before enabling operations that cast a column to text."""
    if semantic_dtype == "category" or isinstance(series.dtype, pd.StringDtype):
        return True

    has_text = False
    for value in series.dropna():
        if isinstance(value, str):
            has_text = True
        elif not isinstance(value, Real):
            return False

    return has_text


def _contains_numeric_values(series: pd.Series) -> bool:
    """Detect numeric values anywhere in a candidate series, including mixed text."""
    try:
        numeric_values = pd.to_numeric(series, errors="coerce")
    except (ArithmeticError, TypeError, ValueError):
        return any(pd.api.types.is_number(value) and not pd.api.types.is_bool(value) for value in series)

    return bool(numeric_values.notna().any())
