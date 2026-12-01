from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from expo_jbm329.services.data_operations.convert import to_float_strict
from expo_jbm329.services.data_operations.text import clean_text
from expo_jbm329.services.data_profile.capabilities import infer_series_capabilities
from expo_jbm329.services.data_profile.semantics import infer_series_semantics


def test_infer_series_capabilities_for_numeric_and_datetime():
    numeric = SimpleNamespace(
        semantic_dtype="float",
        can_clean_text_values=False,
        has_time_component=False,
        can_be_int=True,
        can_be_float=True,
        can_be_datetime=False,
        is_year_like=False,
        can_be_bool=False,
        cardinality_ratio=None,
    )
    caps = infer_series_capabilities(numeric, "object")

    assert caps.can_fill_numeric is True
    assert caps.can_filter_numeric is True
    assert caps.can_convert_to_int is True
    assert caps.can_convert_to_float is True
    assert caps.can_convert_to_string is True


def test_infer_series_capabilities_for_category_and_datetime():
    sem = SimpleNamespace(
        semantic_dtype="category",
        can_clean_text_values=True,
        has_time_component=True,
        can_be_int=False,
        can_be_float=False,
        can_be_datetime=True,
        is_year_like=False,
        can_be_bool=False,
        cardinality_ratio=0.2,
    )
    caps = infer_series_capabilities(sem, "string")

    assert caps.can_clean_text is True
    assert caps.can_regex_text is True
    assert caps.can_convert_to_category is True
    assert caps.can_edit_categories is True


def test_mixed_numeric_text_values_are_cleanable_without_changing_semantic_type() -> None:
    series = pd.Series([0.25, "-", 1, None], dtype=object)

    semantics = infer_series_semantics(series)
    capabilities = infer_series_capabilities(semantics, str(series.dtype))

    assert semantics.semantic_dtype == "other"
    assert semantics.can_clean_text_values is True
    assert capabilities.can_clean_text is True
    assert capabilities.can_regex_text is True
    assert capabilities.can_fill_numeric is False
    assert capabilities.can_filter_numeric is False
    assert semantics.can_be_int is False
    assert semantics.can_be_float is False


def test_cleaning_invalid_marker_enables_strict_float_conversion_without_dropping_rows() -> None:
    source = pd.DataFrame({"percentage": [0.25, "-", 1, None]})

    cleaned = clean_text(source, "percentage", remove="-")
    semantics = infer_series_semantics(cleaned["percentage"])
    capabilities = infer_series_capabilities(semantics, str(cleaned["percentage"].dtype))
    converted = to_float_strict(cleaned, "percentage")

    assert capabilities.can_convert_to_float is True
    assert len(converted) == len(source)
    assert converted["percentage"].iloc[0] == 0.25
    assert pd.isna(converted["percentage"].iloc[1])
    assert converted["percentage"].iloc[2] == 1.0
    assert pd.isna(converted["percentage"].iloc[3])


@pytest.mark.parametrize(
    "values",
    [
        [0.25] * 100 + ["-", 1],
        ["2024-01-01"] * 100 + [0.25],
        ["2020"] * 100 + ["-"],
    ],
)
def test_numeric_values_anywhere_in_series_are_not_inferred_as_dates(values: list[object]) -> None:
    semantics = infer_series_semantics(pd.Series(values, dtype=object))

    assert semantics.can_be_datetime is False


def test_textual_dates_remain_eligible_for_datetime_conversion() -> None:
    semantics = infer_series_semantics(pd.Series(["2024-01-01", "2024-01-03"], dtype="string"))
    capabilities = infer_series_capabilities(semantics, "string")

    assert semantics.can_be_datetime is True
    assert capabilities.can_convert_to_datetime is True


@pytest.mark.parametrize("outlier_position", [100, 500, 1000])
def test_text_cleaning_rejects_nested_values_beyond_inference_samples(outlier_position: int) -> None:
    series = pd.Series(["text"] * outlier_position + [{"unsupported": True}], dtype=object)

    semantics = infer_series_semantics(series)
    capabilities = infer_series_capabilities(semantics, str(series.dtype))

    assert semantics.can_clean_text_values is False
    assert capabilities.can_clean_text is False
    assert capabilities.can_regex_text is False
