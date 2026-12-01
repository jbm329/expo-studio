import pandas as pd
import pytest

from expo_jbm329.services.data_operations.convert import to_float_strict
from expo_jbm329.services.data_operations.fill import (
    EXCEL_ERROR_VALUES,
    count_excel_error_values,
    fillna,
    fillna_mean,
    fillna_median,
    fillna_mode,
    replace_empty_with_nan,
    replace_values_with_missing,
)

# =====================================================================
# fillna (generic)
# =====================================================================


def test_fillna_basic():
    df = pd.DataFrame({"a": [1, None, 2]})

    out = fillna(df, "a", 0)

    assert out is not df
    assert out["a"].tolist() == [1, 0, 2]


def test_fillna_invalid_column():
    df = pd.DataFrame({"a": [1]})

    with pytest.raises(KeyError):
        fillna(df, "b", 0)


# =====================================================================
# fillna_mean
# =====================================================================


def test_fillna_mean_numeric():
    df = pd.DataFrame({"a": [1.0, None, 3.0]})

    out = fillna_mean(df, "a")

    # mean of [1, 3] is 2
    assert out["a"].tolist() == [1.0, 2.0, 3.0]


# =====================================================================
# fillna_median
# =====================================================================


def test_fillna_median_numeric():
    df = pd.DataFrame({"a": [1.0, None, 3.0]})

    out = fillna_median(df, "a")

    # median of [1, 3] is 2
    assert out["a"].tolist() == [1.0, 2.0, 3.0]


# =====================================================================
# fillna_mode
# =====================================================================


def test_fillna_mode_basic():
    df = pd.DataFrame({"a": ["x", "y", "x", None]})

    out = fillna_mode(df, "a")

    assert out["a"].tolist() == ["x", "y", "x", "x"]


def test_fillna_mode_no_mode():
    df = pd.DataFrame({"a": [None, None]})

    out = fillna_mode(df, "a")

    # mode is empty -> value=None -> NA remains
    assert pd.isna(out["a"].iloc[0])
    assert pd.isna(out["a"].iloc[1])


# =====================================================================
# replace_empty_with_nan
# =====================================================================


def test_replace_empty_with_nan_basic():
    df = pd.DataFrame({"a": ["", "   ", "x", None]})

    out = replace_empty_with_nan(df, "a")

    assert pd.isna(out["a"].iloc[0])
    assert pd.isna(out["a"].iloc[1])
    assert out["a"].iloc[2] == "x"
    assert pd.isna(out["a"].iloc[3])


def test_replace_empty_with_nan_invalid_column():
    df = pd.DataFrame({"a": ["x"]})

    with pytest.raises(KeyError):
        replace_empty_with_nan(df, "b")


# =====================================================================
# Excel error values
# =====================================================================


def test_excel_error_values_include_classic_error_codes():
    assert {"#N/A", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#NULL!"} <= set(EXCEL_ERROR_VALUES)


def test_count_excel_error_values_counts_exact_text_only_in_canonical_order():
    series = pd.Series(["#VALUE!", 0.5, "#N/A", "#n/a", " #N/A", "#N/A", None, 3, "text"], dtype=object)

    assert count_excel_error_values(series) == {"#N/A": 2, "#VALUE!": 1}


def test_count_excel_error_values_returns_empty_when_absent():
    assert count_excel_error_values(pd.Series([1.0, None, "x"], dtype=object)) == {}
    assert count_excel_error_values(pd.Series([1.0, 2.0])) == {}


def test_replace_values_with_missing_mixed_object_column_preserves_other_data():
    index = [10, 11, 12, 13, 14, 15, 16]
    df = pd.DataFrame(
        {
            "value": pd.Series([0.25, "#N/A", "-", None, 3, "#DIV/0!", "#n/a"], dtype=object, index=index),
            "other": ["#N/A", "b", "c", "d", "e", "f", "g"],
        },
        index=index,
    )
    original = df.copy(deep=True)

    out = replace_values_with_missing(df, "value", ["#N/A"])

    assert out is not df
    assert out["value"].dtype == object
    assert out.index.tolist() == df.index.tolist()
    assert out["value"].isna().tolist() == [False, True, False, True, False, False, False]
    assert [out["value"].iloc[i] for i in (0, 2, 4, 5, 6)] == [0.25, "-", 3, "#DIV/0!", "#n/a"]
    pd.testing.assert_series_equal(out["other"], df["other"])
    pd.testing.assert_frame_equal(df, original)


def test_replace_values_with_missing_supports_multiple_values():
    df = pd.DataFrame({"value": pd.Series(["#N/A", 1.5, "#DIV/0!", "#REF!"], dtype=object)})

    out = replace_values_with_missing(df, "value", ["#N/A", "#DIV/0!"])

    assert out["value"].isna().tolist() == [True, False, True, False]
    assert out["value"].iloc[3] == "#REF!"


def test_replace_values_with_missing_string_dtype_uses_pd_na():
    df = pd.DataFrame({"value": pd.Series(["#N/A", "x", None], dtype="string")})

    out = replace_values_with_missing(df, "value", ["#N/A"])

    assert out["value"].dtype == pd.StringDtype()
    assert out["value"].iloc[0] is pd.NA
    assert out["value"].iloc[1] == "x"


def test_replace_values_with_missing_without_matches_keeps_column_unchanged():
    df = pd.DataFrame({"value": [1.0, 2.0]})

    out = replace_values_with_missing(df, "value", ["#N/A"])

    pd.testing.assert_frame_equal(out, df)


def test_replace_values_with_missing_then_float_conversion_succeeds():
    df = pd.DataFrame({"value": pd.Series([0.25, "#N/A", 1, None], dtype=object)})

    cleaned = replace_values_with_missing(df, "value", ["#N/A"])
    converted = to_float_strict(cleaned, "value")

    assert converted["value"].tolist()[0] == 0.25
    assert converted["value"].tolist()[2] == 1.0
    assert converted["value"].isna().tolist() == [False, True, False, True]


def test_replace_values_with_missing_rejects_empty_selection():
    df = pd.DataFrame({"value": ["#N/A"]})

    with pytest.raises(ValueError, match="At least one value"):
        replace_values_with_missing(df, "value", [])


def test_replace_values_with_missing_invalid_column():
    df = pd.DataFrame({"value": ["#N/A"]})

    with pytest.raises(KeyError):
        replace_values_with_missing(df, "missing", ["#N/A"])
