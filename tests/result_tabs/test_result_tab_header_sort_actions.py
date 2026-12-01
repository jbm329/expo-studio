from __future__ import annotations

from unittest.mock import MagicMock

import pandas as pd
import pytest
from PyQt6.QtWidgets import QTableView, QWidget

from expo_jbm329.workbench.controllers.result_tabs.result_tab_header_sort_actions import (
    ResultTabHeaderSortActions,
)


def test_sort_actions_call_async_and_apply():
    async_ops = MagicMock()
    resolve = MagicMock(return_value=(True, pd.DataFrame({"a": [2, 1]}), "a", pd.Series([2, 1])))
    apply_new = MagicMock()
    ctrl = ResultTabHeaderSortActions(
        parent=QWidget(),
        dialogs=MagicMock(),
        logger=MagicMock(),
        async_ops=async_ops,
        resolve_df_col_series=resolve,
        apply_new_dataframe=apply_new,
    )

    ctrl.sort_ascending(QTableView(), 0)

    assert async_ops.run_dataframe_operation.called


@pytest.mark.parametrize(
    ("action", "expected_records"),
    [
        ("sort_ascending", ["fraction", "integer", "marker", "missing"]),
        ("sort_descending", ["marker", "integer", "fraction", "missing"]),
    ],
)
def test_mixed_value_sort_action_executes_worker_and_applies_complete_result(action, expected_records):
    frame = pd.DataFrame(
        {"value": [0.25, "-", 1, None], "record": ["fraction", "marker", "integer", "missing"]},
        index=[8, 8, 2, -1],
    )
    original = frame.copy(deep=True)
    async_ops = MagicMock()
    resolve = MagicMock(return_value=(True, frame, "value", frame["value"]))
    apply_new = MagicMock()
    ctrl = ResultTabHeaderSortActions(
        parent=QWidget(),
        dialogs=MagicMock(),
        logger=MagicMock(),
        async_ops=async_ops,
        resolve_df_col_series=resolve,
        apply_new_dataframe=apply_new,
    )

    getattr(ctrl, action)(QTableView(), 0)

    options = async_ops.run_dataframe_operation.call_args.kwargs
    result = options["work"](cancel_cb=lambda: False)
    options["apply_result"](result)

    assert result["record"].tolist() == expected_records
    assert apply_new.call_count == 1
    pd.testing.assert_frame_equal(frame, original)
