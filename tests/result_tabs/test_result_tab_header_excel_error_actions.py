from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QMenu, QTableView, QTabWidget, QWidget

from expo_jbm329.gui.menus.result_tab_column_header_context_menu import ResultTabColumnHeaderContextMenu
from expo_jbm329.gui.menus.result_tab_header_context import build_header_context
from expo_jbm329.services.data_operations.convert import to_float_strict
from expo_jbm329.services.data_profile.profile_cache import ColumnProfileCache
from expo_jbm329.workbench.controllers.result_tabs.result_tab_manager import ResultTabManager

MENU_LABEL = "Replace Excel errors with missing…"


@pytest.fixture
def env(qt_app):
    parent = QWidget()
    tabs = QTabWidget(parent)
    async_ops = MagicMock()
    dialogs = MagicMock()
    status = MagicMock()
    manager = ResultTabManager(
        parent_widget=parent,
        tabs=tabs,
        busy_overlay=SimpleNamespace(run=lambda view, fn, **kwargs: fn()),
        async_ops=async_ops,
        col_profile_cache=ColumnProfileCache(),
        set_status=status,
        dialogs=dialogs,
    )
    tabs.currentChanged.connect(manager.on_tab_changed)
    yield manager, async_ops, dialogs, status
    qt_app.processEvents()
    parent.deleteLater()


def choose_excel_error_action(monkeypatch, manager: ResultTabManager, view: QTableView, column: int) -> None:
    def execute(menu, pos):
        clean = next(action.menu() for action in menu.actions() if action.text() == "Cleanse data…")
        action = next(action for action in clean.actions() if action.text() == MENU_LABEL)
        assert action.isEnabled()
        return action

    monkeypatch.setattr(QMenu, "exec", execute)
    header = view.horizontalHeader()
    manager._on_header_context_menu(view, QPoint(header.sectionViewportPosition(column) + 2, 2))


def test_clean_menu_offers_excel_error_action_for_mixed_column() -> None:
    view = QTableView()
    frame = pd.DataFrame({"share": [0.25, "#N/A", None]})
    context = build_header_context(view=view, df=frame, column=0, column_name="share", only_one_selected=True)

    _, action_map = ResultTabColumnHeaderContextMenu(view).build(context)
    action = next(action for action, action_id in action_map.items() if action_id == "clean.excel_errors")

    assert action.text() == MENU_LABEL
    assert action.isEnabled()


def test_replace_all_excel_errors_applies_and_undoes(env, monkeypatch) -> None:
    manager, async_ops, dialogs, status = env
    source = pd.DataFrame({
        "share": [0.25, "#N/A", None, "#DIV/0!", "#N/A", "-"],
        "record": ["a", "b", "c", "d", "e", "f"],
    })
    original = source.copy(deep=True)
    manager.display_dataframe(source, title="Excel")
    view = manager.active_view()
    tab_id = manager.active_tab_id()
    assert view is not None
    assert tab_id is not None
    dialogs.prompt_choice.return_value = ("All error values: 3", True)

    choose_excel_error_action(monkeypatch, manager, view, 0)

    choices = dialogs.prompt_choice.call_args.kwargs["choices"]
    assert choices == ["All error values: 3", "#N/A: 2", "#DIV/0!: 1"]
    call = async_ops.run_dataframe_operation.call_args.kwargs
    call["apply_result"](call["work"]())

    result = manager.current_df()
    assert result["share"].isna().tolist() == [False, True, True, True, True, False]
    assert result["share"].tolist()[0] == 0.25
    assert result["share"].tolist()[5] == "-"
    assert result["record"].tolist() == original["record"].tolist()
    assert status.call_args.args[0] == "Replaced Excel error values with missing in column: share (3)"
    assert manager._undo.stack_size(tab_id) == 1

    manager.undo()

    pd.testing.assert_frame_equal(manager.current_df(), original)
    dialogs.critical.assert_not_called()


def test_replace_single_selected_excel_error_keeps_others(env, monkeypatch) -> None:
    manager, async_ops, dialogs, _ = env
    manager.display_dataframe(pd.DataFrame({"share": [0.5, "#N/A", "#DIV/0!"]}), title="Excel")
    view = manager.active_view()
    assert view is not None
    dialogs.prompt_choice.return_value = ("#N/A: 1", True)

    choose_excel_error_action(monkeypatch, manager, view, 0)
    call = async_ops.run_dataframe_operation.call_args.kwargs
    call["apply_result"](call["work"]())

    assert manager.current_df()["share"].isna().tolist() == [False, True, False]
    assert manager.current_df()["share"].tolist()[2] == "#DIV/0!"


def test_excel_error_action_then_float_conversion(env, monkeypatch) -> None:
    manager, async_ops, dialogs, _ = env
    manager.display_dataframe(pd.DataFrame({"share": [0.5, "#N/A", 1]}), title="Excel")
    view = manager.active_view()
    assert view is not None
    dialogs.prompt_choice.return_value = ("#N/A: 1", True)

    choose_excel_error_action(monkeypatch, manager, view, 0)
    call = async_ops.run_dataframe_operation.call_args.kwargs
    call["apply_result"](call["work"]())

    converted = to_float_strict(manager.current_df(), "share")
    assert converted["share"].dtype == "float64"
    assert converted["share"].isna().tolist() == [False, True, False]


def test_excel_error_action_without_errors_informs_and_does_nothing(env, monkeypatch) -> None:
    manager, async_ops, dialogs, _ = env
    manager.display_dataframe(pd.DataFrame({"share": [0.5, "-", None]}), title="Excel")
    view = manager.active_view()
    assert view is not None

    choose_excel_error_action(monkeypatch, manager, view, 0)

    dialogs.info.assert_called_once()
    dialogs.prompt_choice.assert_not_called()
    async_ops.run_dataframe_operation.assert_not_called()


def test_excel_error_action_cancelled_does_nothing(env, monkeypatch) -> None:
    manager, async_ops, dialogs, _ = env
    manager.display_dataframe(pd.DataFrame({"share": [0.5, "#N/A"]}), title="Excel")
    view = manager.active_view()
    assert view is not None
    dialogs.prompt_choice.return_value = ("", False)

    choose_excel_error_action(monkeypatch, manager, view, 0)

    async_ops.run_dataframe_operation.assert_not_called()
