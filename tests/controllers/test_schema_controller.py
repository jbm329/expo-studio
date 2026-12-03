from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import duckdb
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QTreeWidgetItem, QWidget

from expo_jbm329.db import base
from expo_jbm329.db.dialects.ansi import AnsiDialect
from expo_jbm329.db.dialects.duckdb import DuckDbDialect
from expo_jbm329.db.dialects.mssql import MssqlDialect
from expo_jbm329.db.dialects.mysql import MySqlDialect
from expo_jbm329.db.dialects.postgres import PostgresDialect
from expo_jbm329.db.dialects.sqlite import SqliteDialect
from expo_jbm329.gui.widgets.schema_tree_widget import SchemaTreeWidget
from expo_jbm329.services.connection_session_service import (
    ConnectionState,
    connect_job_scope,
    connection_job_scopes,
)
from expo_jbm329.utils.format_utils import fmt_int
from expo_jbm329.workbench.controllers.connection_controller import SchemaLoadRequest
from expo_jbm329.workbench.controllers.schema_controller import SchemaController
from tests.qt_stubs import StubTree


class StubIconService:
    def __init__(self):
        self.calls = []

    def get(self, icon_id):
        self.calls.append(icon_id)
        return QIcon()


class StubSchemaEntry:
    def __init__(self):
        self.db_name = "TestDB"
        self.tables = [{"schema": "dbo", "name": "Tbl"}]
        self.views = [{"schema": "dbo", "name": "View1"}]
        self.columns = {("dbo", "Tbl"): [{"COLUMN_NAME": "A", "DATA_TYPE": "int", "IS_NULLABLE": "YES"}]}


class StubSchemaMgr:
    def __init__(self):
        self.entry = StubSchemaEntry()
        self.progress_cb = None
        self.runner = None
        self.cache_valid = False
        self.cleared: list[str] = []
        self.committed: list[str] = []

    def fetch_schema(self, conn, corr_id=None):
        return self.entry

    def commit_schema(self, conn, entry, *, is_current=None, corr_id=None):
        if is_current is not None and not is_current():
            return False
        self.committed.append(conn)
        return True

    def is_cache_valid(self, conn):
        return self.cache_valid

    def clear_for(self, conn):
        self.cleared.append(conn)

    def prefetch_columns_async(self, conn, corr_id=None):
        return None

    def get_cache_for(self, conn):
        return self.entry

    def set_job_runner(self, fn):
        self.runner = fn


_NO_RESULT = object()


class DummyAsyncOps:
    """Records operations and, unless ``auto_run`` is off, completes them at once like a finished job."""

    def __init__(self):
        self.operations: list[dict[str, object]] = []
        self.auto_run = True

    def run_operation(self, **kwargs):
        self.operations.append(kwargs)
        if self.auto_run:
            self.complete(kwargs)
        return SimpleNamespace()

    @staticmethod
    def complete(operation, result=_NO_RESULT):
        value = operation["work"]() if result is _NO_RESULT else result
        stale_check = operation.get("stale_check")
        if stale_check is None or not stale_check():
            operation["on_result"](value)
        on_finished = operation.get("on_finished")
        if on_finished is not None:
            on_finished()


class LoadOutcome:
    def __init__(self):
        self.loaded = 0
        self.failures: list[Exception] = []

    def on_loaded(self):
        self.loaded += 1


def load(ctrl, name="Conn1", *, force_refresh=False, is_current=lambda: True):
    outcome = LoadOutcome()
    ctrl.load_schema_tree(
        SchemaLoadRequest(
            connection_name=name,
            force_refresh=force_refresh,
            scope=connect_job_scope(name),
            is_current=is_current,
            on_loaded=outcome.on_loaded,
            on_failed=outcome.failures.append,
        )
    )
    return outcome


class DummyJobMgr:
    def __init__(self):
        self.cancelled_scopes: list[str] = []

    def cancel_scope(self, scope):
        self.cancelled_scopes.append(scope)
        return 0


def make_ctrl(
    resolve_dialect=None, open_object_properties=None, states=None, tree_widget: SchemaTreeWidget | None = None
):
    tree = StubTree() if tree_widget is None else tree_widget
    schema_mgr = StubSchemaMgr()
    status_msgs: list[tuple[str, int | None]] = []
    inserted_sql: list[str] = []
    dialogs = SimpleNamespace(critical=MagicMock())
    connect_connection = MagicMock()
    disconnect_connection = MagicMock()
    restore_baseline_status = MagicMock()

    ctrl = SchemaController(
        parent_widget=QWidget(),
        tree_widget=tree,
        schema_mgr=schema_mgr,
        async_ops=DummyAsyncOps(),
        job_mgr=DummyJobMgr(),
        create_tab_for_connection=lambda name: SimpleNamespace(name=name),
        insert_sql_into_tab=lambda tab, sql: inserted_sql.append(sql),
        set_status=lambda msg, timeout: status_msgs.append((msg, timeout)),
        icon_service=StubIconService(),
        get_current_connection=lambda: "Conn1",
        connection_state=lambda name: (states or {}).get(name, ConnectionState.CONNECTED),
        connect_connection=connect_connection,
        refresh_connection=MagicMock(),
        disconnect_connection=disconnect_connection,
        restore_baseline_status=restore_baseline_status,
        dialogs=dialogs,
        resolve_dialect=resolve_dialect or (lambda _conn: MssqlDialect()),
        open_object_properties=open_object_properties,
    )
    return ctrl, tree, schema_mgr, inserted_sql, status_msgs, dialogs, connect_connection, disconnect_connection


def test_schema_error_and_progress_use_explicit_formatting_context(monkeypatch):
    from expo_jbm329.utils.i18n_utils import translate_fmt
    from expo_jbm329.workbench.controllers import schema_controller

    ctrl, _, _, _, status, dialogs, _, _ = make_ctrl()
    formatter = MagicMock(wraps=translate_fmt)
    monkeypatch.setattr(schema_controller, "translate_fmt", formatter)

    ctrl._report_schema_error(ValueError("failure {literal} %1"), "Conn1")
    assert dialogs.critical.call_args.kwargs["text"] == "Could not load schema. \n\nfailure {literal} %1"
    assert status[-1] == ("Failed to load schema", 6000)
    ctrl._on_schema_progress_ui(2, 5)
    assert status[-1] == ("Preloading schema… 2/5", 1500)
    assert [call.args[0] for call in formatter.call_args_list] == ["SchemaController", "SchemaController"]
    assert not hasattr(SchemaController, "_tr_fmt")


def test_refresh_connections_builds_tree():
    ctrl, tree, *_ = make_ctrl()

    ctrl.refresh_connections(["Conn1"])

    assert tree.topLevelItemCount() == 1
    item = tree.topLevelItem(0)
    assert item.text(0) == "Conn1"


def test_connection_arrows_follow_loaded_schema_through_reconnect() -> None:
    states = {"Conn1": ConnectionState.DISCONNECTED}
    tree = SchemaTreeWidget()
    ctrl, *_ = make_ctrl(states=states, tree_widget=tree)
    ctrl.refresh_connections(["Conn1"])
    node = tree.topLevelItem(0)
    assert node is not None
    model = tree.model()
    assert model is not None

    assert not model.hasChildren(tree.indexFromItem(node))
    assert not node.isExpanded()

    for _ in range(2):
        states["Conn1"] = ConnectionState.CONNECTING
        ctrl.render_connection_state("Conn1")
        assert not model.hasChildren(tree.indexFromItem(node))

        assert load(ctrl).loaded == 1
        states["Conn1"] = ConnectionState.CONNECTED
        ctrl.render_connection_state("Conn1")
        assert model.hasChildren(tree.indexFromItem(node))
        assert node.isExpanded()
        node.setExpanded(False)
        assert model.hasChildren(tree.indexFromItem(node))
        node.setExpanded(True)

        states["Conn1"] = ConnectionState.DISCONNECTED
        ctrl.render_connection_state("Conn1")
        ctrl.render_connection_state("Conn1")
        assert node.childCount() == 0
        assert not model.hasChildren(tree.indexFromItem(node))
        assert not node.isExpanded()
        assert node.text(0) == "Conn1"
        assert not node.font(0).bold()


@pytest.mark.parametrize("cancelled", [False, True], ids=["failed", "cancelled"])
def test_unsuccessful_connect_keeps_connection_arrow_hidden(cancelled: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    states = {"Conn1": ConnectionState.DISCONNECTED}
    tree = SchemaTreeWidget()
    ctrl, _, schema_mgr, *_ = make_ctrl(states=states, tree_widget=tree)
    ctrl.refresh_connections(["Conn1"])
    node = tree.topLevelItem(0)
    assert node is not None
    states["Conn1"] = ConnectionState.CONNECTING
    ctrl.render_connection_state("Conn1")
    ctrl._async_ops.auto_run = False
    error = ConnectionError("Server unavailable")

    def fail_fetch(_conn: str, corr_id: str | None = None) -> None:
        raise error

    if not cancelled:
        monkeypatch.setattr(schema_mgr, "fetch_schema", fail_fetch)
    outcome = load(ctrl, is_current=lambda: states["Conn1"] == ConnectionState.CONNECTING)
    if cancelled:
        states["Conn1"] = ConnectionState.DISCONNECTED
        ctrl.render_connection_state("Conn1")
    ctrl._async_ops.complete(ctrl._async_ops.operations[-1])
    assert outcome.loaded == 0
    assert len(outcome.failures) == (0 if cancelled else 1)

    states["Conn1"] = ConnectionState.DISCONNECTED
    ctrl.render_connection_state("Conn1")
    model = tree.model()
    assert model is not None
    assert not model.hasChildren(tree.indexFromItem(node))
    assert node.childCount() == 0
    assert not node.isExpanded()
    assert node.text(0) == "Conn1"


@pytest.mark.parametrize("expanded", [False, True], ids=["collapsed", "expanded"])
def test_connection_list_sync_preserves_other_connection_arrows(expanded: bool) -> None:
    states = {
        "Conn1": ConnectionState.CONNECTED,
        "Conn2": ConnectionState.DISCONNECTED,
        "New": ConnectionState.DISCONNECTED,
    }
    tree = SchemaTreeWidget()
    ctrl, *_ = make_ctrl(states=states, tree_widget=tree)
    ctrl.refresh_connections(["Conn1", "Conn2"])
    assert load(ctrl).loaded == 1
    connected = tree.topLevelItem(0)
    disconnected = tree.topLevelItem(1)
    assert connected is not None
    assert disconnected is not None
    database = connected.child(0)
    connected.setExpanded(expanded)

    ctrl.refresh_connections(["Conn2", "Conn1", "New"])

    assert tree.topLevelItem(0) is disconnected
    assert tree.topLevelItem(1) is connected
    assert connected.child(0) is database
    assert connected.isExpanded() is expanded
    model = tree.model()
    assert model is not None
    assert model.hasChildren(tree.indexFromItem(connected))
    assert not model.hasChildren(tree.indexFromItem(disconnected))
    new = tree.topLevelItem(2)
    assert new is not None
    assert not model.hasChildren(tree.indexFromItem(new))


def test_prefetch_jobs_run_in_the_connection_scope_cancelled_by_teardown():
    ctrl, _, schema_mgr, *_ = make_ctrl()

    schema_mgr.runner(None, lambda conn: {}, "Conn1", started_msg="Prefetch", corr_id="c1", connection_name="Conn1")

    scope = ctrl._async_ops.operations[-1]["scope"]
    assert scope == "db:prefetch:Conn1"
    assert scope in connection_job_scopes("Conn1")


def test_refresh_cancels_the_connection_schema_work_and_delegates_to_the_owner():
    ctrl, _, _, _, _, dialogs, _, _ = make_ctrl()
    ctrl.refresh_connections(["Conn1"])

    ctrl.refresh_current_schema()

    assert ctrl._job_mgr.cancelled_scopes == ["db:schema:Conn1", "db:prefetch:Conn1"]
    refresh = ctrl._refresh_connection
    refresh.assert_called_once()
    name, on_failed = refresh.call_args.args
    assert name == "Conn1"
    on_failed(OSError("server went away"))
    assert dialogs.critical.call_args.kwargs["text"] == "Could not load schema. \n\nserver went away"


def test_load_schema_tree_builds_schema_nodes():
    ctrl, tree, schema_mgr, inserted_sql, status_msgs, dialogs, *_ = make_ctrl()

    ctrl.refresh_connections(["Conn1"])
    outcome = load(ctrl)

    root = tree.topLevelItem(0)
    db_item = root.child(0)
    assert db_item.text(0) == "TestDB"
    assert db_item.childCount() == 2
    assert status_msgs[-1][0] == "Finished loading schema"
    assert outcome.loaded == 1
    assert outcome.failures == []
    assert schema_mgr.committed == ["Conn1"]


def test_load_schema_tree_runs_in_the_background_without_blocking_the_window(monkeypatch):
    from PyQt6.QtWidgets import QApplication

    process_events = MagicMock()
    override_cursor = MagicMock()
    monkeypatch.setattr(QApplication, "processEvents", process_events)
    monkeypatch.setattr(QApplication, "setOverrideCursor", override_cursor)
    ctrl, tree, *_ = make_ctrl()
    ctrl._async_ops.auto_run = False
    ctrl.refresh_connections(["Conn1"])

    outcome = load(ctrl)

    operation = ctrl._async_ops.operations[-1]
    assert operation["scope"] == "db:connect:Conn1"
    assert operation["runner"] == "thread"
    assert operation["foreground"] is False
    assert outcome.loaded == 0
    assert tree.topLevelItem(0).childCount() == 0
    process_events.assert_not_called()
    override_cursor.assert_not_called()

    ctrl._async_ops.complete(operation)

    assert outcome.loaded == 1
    assert tree.topLevelItem(0).childCount() == 1


def test_load_schema_tree_shows_a_valid_cache_without_a_job():
    ctrl, tree, schema_mgr, *_ = make_ctrl()
    schema_mgr.cache_valid = True
    ctrl.refresh_connections(["Conn1"])

    outcome = load(ctrl)

    assert ctrl._async_ops.operations == []
    assert outcome.loaded == 1
    assert tree.topLevelItem(0).childCount() == 1


def test_load_schema_tree_force_refresh_discards_the_cache():
    ctrl, _, schema_mgr, *_ = make_ctrl()
    schema_mgr.cache_valid = True
    ctrl.refresh_connections(["Conn1"])

    outcome = load(ctrl, force_refresh=True)

    assert schema_mgr.cleared == ["Conn1"]
    assert len(ctrl._async_ops.operations) == 1
    assert outcome.loaded == 1


def test_load_schema_tree_reports_the_original_failure():
    ctrl, tree, schema_mgr, *_ = make_ctrl()
    error = ConnectionError("Login failed")
    schema_mgr.fetch_schema = MagicMock(side_effect=error)
    ctrl.refresh_connections(["Conn1"])

    outcome = load(ctrl)

    assert outcome.failures == [error]
    assert outcome.loaded == 0
    assert schema_mgr.committed == []
    assert tree.topLevelItem(0).childCount() == 0


@pytest.mark.parametrize("ending", ["cancelled", "worker_error", "no_result"])
def test_load_schema_tree_fails_a_job_that_ends_without_a_schema(ending):
    ctrl, *_ = make_ctrl()
    ctrl._async_ops.auto_run = False
    ctrl.refresh_connections(["Conn1"])
    outcome = load(ctrl)
    operation = ctrl._async_ops.operations[-1]

    if ending == "cancelled":
        ctrl._async_ops.complete(operation, result=None)
    else:
        if ending == "worker_error":
            operation["on_error"]("Traceback ...")
        operation["on_finished"]()

    assert outcome.loaded == 0
    assert len(outcome.failures) == 1
    assert isinstance(outcome.failures[0], RuntimeError)


def test_load_schema_tree_discards_a_result_that_became_stale():
    ctrl, tree, schema_mgr, *_ = make_ctrl()
    ctrl._async_ops.auto_run = False
    ctrl.refresh_connections(["Conn1"])
    current = {"value": True}
    outcome = load(ctrl, is_current=lambda: current["value"])
    operation = ctrl._async_ops.operations[-1]

    current["value"] = False
    ctrl._async_ops.complete(operation)
    operation["on_error"]("Traceback ...")

    assert outcome.loaded == 0
    assert outcome.failures == []
    assert schema_mgr.committed == []
    assert tree.topLevelItem(0).childCount() == 0


def test_load_schema_tree_discards_a_load_superseded_by_a_newer_one():
    ctrl, tree, schema_mgr, *_ = make_ctrl()
    ctrl._async_ops.auto_run = False
    ctrl.refresh_connections(["Conn1"])
    first = load(ctrl)
    second = load(ctrl)
    first_operation, second_operation = ctrl._async_ops.operations

    ctrl._async_ops.complete(first_operation)
    assert (first.loaded, first.failures) == (0, [])
    assert tree.topLevelItem(0).childCount() == 0

    ctrl._async_ops.complete(second_operation)
    assert second.loaded == 1
    assert schema_mgr.committed == ["Conn1"]


@pytest.mark.parametrize(
    ("state", "icon", "bold", "label"),
    [
        (ConnectionState.CONNECTED, "connected", True, "Conn1"),
        (ConnectionState.CONNECTING, "disconnected", False, "Conn1 (connecting…)"),
        (ConnectionState.DISCONNECTED, "disconnected", False, "Conn1"),
    ],
)
def test_connection_nodes_render_owner_state(state, icon, bold, label):
    states = {"Conn1": state}
    ctrl, tree, *_ = make_ctrl(states=states)
    icons = ctrl._icon_service

    ctrl.refresh_connections(["Conn1"])

    node = tree.topLevelItem(0)
    assert node.data(0, Qt.ItemDataRole.UserRole)["connected"] is (state == ConnectionState.CONNECTED)
    assert icons.calls[-1] == icon
    assert node.font(0).bold() is bold
    assert node.text(0) == label


def test_connecting_label_is_removed_when_the_state_changes():
    states = {"Conn1": ConnectionState.CONNECTING}
    ctrl, tree, *_ = make_ctrl(states=states)
    ctrl.refresh_connections(["Conn1"])
    node = tree.topLevelItem(0)

    for state in (ConnectionState.CONNECTED, ConnectionState.CONNECTING, ConnectionState.DISCONNECTED):
        states["Conn1"] = state
        ctrl.render_connection_state("Conn1")
        assert node.text(0) == ("Conn1 (connecting…)" if state == ConnectionState.CONNECTING else "Conn1")
    assert node.data(0, Qt.ItemDataRole.UserRole)["name"] == "Conn1"


def test_render_connection_state_drops_children_only_when_disconnected():
    states = {"Conn1": ConnectionState.CONNECTING}
    ctrl, tree, *_ = make_ctrl(states=states)
    ctrl.refresh_connections(["Conn1"])
    load(ctrl, "Conn1")
    node = tree.topLevelItem(0)

    states["Conn1"] = ConnectionState.CONNECTED
    ctrl.render_connection_state("Conn1")
    assert node.childCount() == 1
    assert node.data(0, Qt.ItemDataRole.UserRole)["connected"] is True

    states["Conn1"] = ConnectionState.DISCONNECTED
    ctrl.render_connection_state("Conn1")
    ctrl.render_connection_state("Conn1")
    ctrl.render_connection_state("Missing")
    assert node.childCount() == 0
    assert node.data(0, Qt.ItemDataRole.UserRole)["connected"] is False


def test_load_schema_tree_leaves_node_state_to_the_owner():
    states = {"Conn1": ConnectionState.CONNECTING}
    ctrl, tree, *_ = make_ctrl(states=states)
    ctrl.refresh_connections(["Conn1"])

    load(ctrl, "Conn1")

    node = tree.topLevelItem(0)
    assert node.childCount() == 1
    assert node.data(0, Qt.ItemDataRole.UserRole)["connected"] is False
    assert node.data(0, Qt.ItemDataRole.UserRole)["db_name"] == "TestDB"


def test_load_schema_tree_discards_schema_loaded_after_disconnect():
    states = {"Conn1": ConnectionState.CONNECTING}
    ctrl, tree, schema_mgr, *_ = make_ctrl(states=states)
    ctrl.refresh_connections(["Conn1"])
    fetch_schema = schema_mgr.fetch_schema

    def fetch_then_disconnect(conn, corr_id=None):
        states[conn] = ConnectionState.DISCONNECTED
        return fetch_schema(conn, corr_id=corr_id)

    schema_mgr.fetch_schema = fetch_then_disconnect

    outcome = load(ctrl, is_current=lambda: states["Conn1"] != ConnectionState.DISCONNECTED)

    assert tree.topLevelItem(0).childCount() == 0
    assert (outcome.loaded, outcome.failures) == (0, [])


@pytest.mark.parametrize(
    ("state", "action"),
    [
        (ConnectionState.CONNECTED, "Disconnect"),
        (ConnectionState.CONNECTING, "Disconnect"),
        (ConnectionState.DISCONNECTED, "Connect"),
    ],
)
def test_connection_menu_follows_owner_state(monkeypatch, state, action):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QMenu

    from expo_jbm329.workbench.controllers import schema_controller

    ctrl, tree, *_ = make_ctrl(states={"Conn1": state})
    ctrl.refresh_connections(["Conn1"])
    node = tree.topLevelItem(0)
    # A stale node flag must not decide which action is offered.
    meta = node.data(0, Qt.ItemDataRole.UserRole)
    node.setData(0, Qt.ItemDataRole.UserRole, {**meta, "connected": state != ConnectionState.CONNECTED})
    menus = []

    class Menu(QMenu):
        def exec(self, _pos):
            menus.append([act.text() for act in self.actions()])

    monkeypatch.setattr(schema_controller, "QMenu", Menu)
    ctrl._on_connection_context_menu(node, node.data(0, Qt.ItemDataRole.UserRole), QPoint())

    assert menus[0][-1] == action


def test_item_expanded_uses_cache():
    ctrl, tree, schema_mgr, inserted_sql, status_msgs, dialogs, *_ = make_ctrl()

    ctrl.refresh_connections(["Conn1"])
    load(ctrl, "Conn1")
    tbl_item = tree.topLevelItem(0).child(0).child(0).child(0)

    ctrl._on_item_expanded(tbl_item)

    assert tbl_item.childCount() == 1
    child = tbl_item.child(0)
    assert child.data(0, Qt.ItemDataRole.UserRole)["type"] == "column"


def test_double_click_table_inserts_select(monkeypatch):
    # No connection config -> service init fails -> dialect-aware ANSI fallback.
    monkeypatch.setattr("expo_jbm329.db.base.read_connections", dict)
    ctrl, tree, schema_mgr, inserted_sql, *_ = make_ctrl()

    ctrl.refresh_connections(["Conn1"])
    load(ctrl, "Conn1")
    tbl_item = tree.topLevelItem(0).child(0).child(0).child(0)

    ctrl._on_item_double_clicked(tbl_item)

    assert inserted_sql
    assert inserted_sql[0] == 'SELECT * FROM "dbo"."Tbl"'


def test_insert_select_columns_uses_single_indent_for_projected_columns(monkeypatch):
    ctrl, tree, schema_mgr, inserted_sql, *_ = make_ctrl()
    ctrl.refresh_connections(["Conn1"])
    load(ctrl, "Conn1")
    tbl_item = tree.topLevelItem(0).child(0).child(0).child(0)

    monkeypatch.setattr(
        "expo_jbm329.workbench.controllers.schema_controller.build_select_columns_auto",
        lambda *args, **kwargs: "SELECT\n    [A],\n    [B]\nFROM [dbo].[Tbl];",
    )

    ctrl._insert_select_columns(
        tbl_item,
        {"schema": "dbo", "name": "Tbl", "type": "table"},
        with_schema=False,
    )

    assert inserted_sql == ["SELECT\n    [A],\n    [B]\nFROM [dbo].[Tbl];"]


def test_reload_settings_updates_top_n():
    ctrl, *_ = make_ctrl()

    ctrl.reload_settings({"workbench": {"gen_top_n": 500}})

    assert ctrl._gen_top_n == 500


def _loaded_table_item(ctrl, tree):
    ctrl.refresh_connections(["Conn1"])
    load(ctrl, "Conn1")
    return tree.topLevelItem(0).child(0).child(0).child(0)


def test_init_registers_drag_text_provider():
    ctrl, tree, *_ = make_ctrl()

    assert tree.drag_text_provider == ctrl.build_drag_text


@pytest.mark.parametrize(
    ("dialect", "expected_table", "expected_column"),
    [
        (MssqlDialect(), "[dbo].[Tbl]", "[dbo].[Tbl].[A]"),
        (MySqlDialect(), "`dbo`.`Tbl`", "`dbo`.`Tbl`.`A`"),
        (PostgresDialect(), '"dbo"."Tbl"', '"dbo"."Tbl"."A"'),
        (SqliteDialect(), '"dbo"."Tbl"', '"dbo"."Tbl"."A"'),
        (DuckDbDialect(), '"dbo"."Tbl"', '"dbo"."Tbl"."A"'),
    ],
)
def test_build_drag_text_uses_connection_dialect(dialect, expected_table, expected_column):
    resolved = []

    def resolve(conn):
        resolved.append(conn)
        return dialect

    ctrl, tree, *_ = make_ctrl(resolve_dialect=resolve)
    tbl_item = _loaded_table_item(ctrl, tree)
    ctrl._on_item_expanded(tbl_item)
    col_item = tbl_item.child(0)

    assert ctrl.build_drag_text([tbl_item]) == expected_table
    assert ctrl.build_drag_text([col_item]) == expected_column
    assert set(resolved) == {"Conn1"}


def test_build_drag_text_groups_items_per_connection():
    dialects = {"Conn1": MssqlDialect(), "Conn2": MySqlDialect()}
    ctrl, tree, *_ = make_ctrl(resolve_dialect=dialects.__getitem__)
    ctrl.refresh_connections(["Conn1", "Conn2"])
    load(ctrl, "Conn1")
    load(ctrl, "Conn2")
    item1 = tree.topLevelItem(0).child(0).child(0).child(0)
    item2 = tree.topLevelItem(1).child(0).child(0).child(0)

    assert ctrl.build_drag_text([item1, item2]) == "[dbo].[Tbl]\n`dbo`.`Tbl`"


def test_build_drag_text_without_connection_uses_ansi():
    ctrl, *_ = make_ctrl()
    orphan = QTreeWidgetItem(["dbo.T"])
    orphan.setData(0, Qt.ItemDataRole.UserRole, {"type": "table", "schema": "dbo", "name": "T"})

    assert ctrl.build_drag_text([orphan]) == '"dbo"."T"'


@pytest.mark.parametrize(
    ("dialect", "top_n", "expected"),
    [
        (MssqlDialect(), 500, ("SELECT * TOP 500", "SELECT TOP 500", "SELECT TOP 500 (schema)")),
        (MySqlDialect(), 500, ("SELECT * LIMIT 500", "SELECT LIMIT 500", "SELECT LIMIT 500 (schema)")),
        (
            PostgresDialect(),
            2000,
            (
                f"SELECT * LIMIT {fmt_int(2000)}",
                f"SELECT LIMIT {fmt_int(2000)}",
                f"SELECT LIMIT {fmt_int(2000)} (schema)",
            ),
        ),
        (PostgresDialect(), 1000, ("SELECT * LIMIT 1000", "SELECT LIMIT 1000", "SELECT LIMIT 1000 (schema)")),
        (PostgresDialect(), 500, ("SELECT * LIMIT 500", "SELECT LIMIT 500", "SELECT LIMIT 500 (schema)")),
        (SqliteDialect(), 0, ("SELECT *", "SELECT", "SELECT (schema)")),
        (DuckDbDialect(), 500, ("SELECT * LIMIT 500", "SELECT LIMIT 500", "SELECT LIMIT 500 (schema)")),
    ],
)
def test_select_menu_labels_are_dialect_aware(dialect, top_n, expected):
    ctrl, *_ = make_ctrl()
    ctrl.reload_settings({"workbench": {"gen_top_n": top_n}})

    assert ctrl._select_menu_labels(dialect) == expected


@pytest.mark.parametrize("dialect", [PostgresDialect(), DuckDbDialect()])
def test_ansi_table_double_click_and_context_menu_queries(monkeypatch, dialect):
    ctrl, tree, schema_mgr, inserted_sql, *_ = make_ctrl(resolve_dialect=lambda _conn: dialect)
    ctrl.refresh_connections(["Conn1"])
    load(ctrl, "Conn1")
    tbl_item = tree.topLevelItem(0).child(0).child(0).child(0)

    meta = {"schema": "public", "name": "users", "type": "table"}
    tbl_item.setData(0, Qt.ItemDataRole.UserRole, meta)

    # Mock build_select_columns_auto to simulate DB metadata returned for PostgreSQL
    def _mock_build_select(conn, schema, name, top_n=None, with_schema=False, corr_id=None):
        cols = ['"public"."users"."id"', '"public"."users"."name"'] if with_schema else ['"id"', '"name"']
        indent = "    "
        proj = f",\n{indent}".join(cols)
        limit_str = f" LIMIT {top_n}" if top_n else ""
        return f'SELECT\n{indent}{proj}\nFROM "{schema}"."{name}"{limit_str};'

    monkeypatch.setattr(
        "expo_jbm329.workbench.controllers.schema_controller.build_select_columns_auto",
        _mock_build_select,
    )
    monkeypatch.setattr(
        "expo_jbm329.workbench.controllers.schema_controller.build_select_star",
        lambda conn, schema, name, top_n=None: (
            f'SELECT *\nFROM "{schema}"."{name}"' + (f" LIMIT {top_n}" if top_n else "") + ";"
        ),
    )

    # 1. Double-click table node (triggers SELECT columns without schema)
    ctrl._on_item_double_clicked(tbl_item)
    assert inserted_sql[-1] == 'SELECT\n    "id",\n    "name"\nFROM "public"."users" LIMIT 1000;'

    # 2. Context menu: SELECT * LIMIT 1,000
    ctrl._insert_select_star(tbl_item, meta)
    assert inserted_sql[-1] == 'SELECT *\nFROM "public"."users" LIMIT 1000;'

    # 3. Context menu: SELECT LIMIT 1,000 (columns without schema)
    ctrl._insert_select_columns(tbl_item, meta, with_schema=False)
    assert inserted_sql[-1] == 'SELECT\n    "id",\n    "name"\nFROM "public"."users" LIMIT 1000;'

    # 4. Context menu: SELECT LIMIT 1,000 (schema) (columns with schema)
    ctrl._insert_select_columns(tbl_item, meta, with_schema=True)
    assert inserted_sql[-1] == (
        'SELECT\n    "public"."users"."id",\n    "public"."users"."name"\nFROM "public"."users" LIMIT 1000;'
    )


@pytest.mark.parametrize("kind", ["table", "view"])
@pytest.mark.parametrize(
    "dialect", [MssqlDialect(), PostgresDialect(), MySqlDialect(), SqliteDialect(), DuckDbDialect(), AnsiDialect()]
)
def test_properties_menu_uses_clicked_connection_and_supported_provider(monkeypatch, kind, dialect):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QMenu

    from expo_jbm329.db.core.object_properties import SchemaObjectIdentity, SchemaObjectKind
    from expo_jbm329.workbench.controllers import schema_controller

    opened = MagicMock()
    supported = not isinstance(dialect, AnsiDialect)
    ctrl, tree, *_ = make_ctrl(lambda _name: dialect, opened)
    ctrl.refresh_connections(["Clicked"])
    load(ctrl, "Clicked")
    item = tree.topLevelItem(0).child(0).child(0).child(0)
    item.setData(0, Qt.ItemDataRole.UserRole, {"type": kind, "schema": "dbo", "name": "Object"})
    tree.itemAt = lambda _pos: item
    menus = []

    class Menu(QMenu):
        def exec(self, _pos):
            menus.append([action.text() for action in self.actions()])
            return next((action for action in self.actions() if action.text() == "Properties"), None)

    monkeypatch.setattr(schema_controller, "QMenu", Menu)
    ctrl._on_context_menu(QPoint())
    assert ("Properties" in menus[0]) == supported
    if supported:
        opened.assert_called_once_with("Clicked", SchemaObjectIdentity("dbo", "Object", SchemaObjectKind(kind)))
    else:
        opened.assert_not_called()


@pytest.mark.parametrize("kind", ["database", "group", "column", "connection"])
def test_properties_action_is_not_used_for_other_nodes(monkeypatch, kind):
    from PyQt6.QtCore import QPoint

    opened = MagicMock()
    ctrl, tree, *_ = make_ctrl(open_object_properties=opened)
    ctrl.refresh_connections(["Clicked"])
    item = tree.topLevelItem(0)
    item.setData(0, Qt.ItemDataRole.UserRole, {"type": kind, "name": "Object", "schema": "dbo"})
    tree.itemAt = lambda _pos: item
    monkeypatch.setattr(SchemaController, "_on_column_context_menu", lambda *_args: None)
    monkeypatch.setattr(SchemaController, "_on_connection_context_menu", lambda *_args: None)
    ctrl._on_context_menu(QPoint())
    opened.assert_not_called()


def test_duckdb_drag_text_escapes_quoted_schema_table_and_column():
    ctrl, tree, *_ = make_ctrl(resolve_dialect=lambda _conn: DuckDbDialect())
    table = _loaded_table_item(ctrl, tree)
    table.setData(0, Qt.ItemDataRole.UserRole, {"type": "table", "schema": 'a"b', "name": "it's"})
    column = QTreeWidgetItem(table, ['c"d'])
    column.setData(0, Qt.ItemDataRole.UserRole, {"type": "column", "schema": 'a"b', "table": "it's", "column": 'c"d'})
    assert ctrl.build_drag_text([table]) == '"a""b"."it\'s"'
    assert ctrl.build_drag_text([column]) == '"a""b"."it\'s"."c""d"'


def test_duckdb_schema_actions_generate_executable_queries(tmp_path, monkeypatch):
    path = tmp_path / "schema-actions.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("""
            CREATE SCHEMA "s""q";
            CREATE TABLE "s""q"."o'x" ("c""q" INTEGER);
            INSERT INTO "s""q"."o'x" VALUES (7), (7), (7);
        """)
    monkeypatch.setattr(base, "read_connections", lambda: {"Conn1": {"db_type": "duckdb", "database": str(path)}})
    try:
        ctrl, tree, manager, inserted_sql, *_ = make_ctrl(resolve_dialect=lambda _conn: DuckDbDialect())
        ctrl.reload_settings({"workbench": {"gen_top_n": 2}})
        manager.entry.tables = base.list_tables("Conn1")
        manager.entry.views = []
        manager.entry.columns = base.list_all_columns_map("Conn1")
        table = _loaded_table_item(ctrl, tree)
        meta = table.data(0, Qt.ItemDataRole.UserRole)
        ctrl._on_item_double_clicked(table)
        ctrl._insert_select_star(table, meta)
        ctrl._insert_select_columns(table, meta, with_schema=True)
        ctrl._on_item_expanded(table)
        ctrl._on_item_double_clicked(table.child(0))

        assert len(inserted_sql) == 4
        for sql in inserted_sql:
            assert '"s""q"."o\'x"' in sql
            result = base.execute_sql_safe("Conn1", sql)
            assert result.ok
            assert list(result.data.columns) == ['c"q']
            assert result.data.iloc[:, 0].tolist() == ([7] if "DISTINCT" in sql else [7, 7])
        assert all("LIMIT 2" in sql for sql in inserted_sql[:3])
    finally:
        base.close_connection("Conn1")
