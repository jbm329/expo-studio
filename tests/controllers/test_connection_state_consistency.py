"""Connection state shared by the schema browser and the SQL editor tabs.

The harness wires the real connection, schema and editor controllers through
``wire_connection_state``, like ``WorkbenchServices.build``. Strict xfail markers
document known inconsistencies; the change that fixes an inconsistency removes its marker.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon, QTextDocument
from PyQt6.QtWidgets import QTabWidget, QTreeWidgetItem, QWidget

from expo_jbm329.app.settings.config_store import load_settings, save_settings
from expo_jbm329.app.settings.json_types import object_or_empty
from expo_jbm329.db.dialects.sqlite import SqliteDialect
from expo_jbm329.gui.widgets.schema_tree_widget import SchemaTreeWidget
from expo_jbm329.services.connection_session_service import ConnectionSessionService, ConnectionState
from expo_jbm329.services.schema_cache import SchemaCacheEntry
from expo_jbm329.services.schema_model import build_schema_dict
from expo_jbm329.services.settings_service import SettingsService
from expo_jbm329.workbench.controllers import schema_controller
from expo_jbm329.workbench.controllers.connection_controller import ConnectionController
from expo_jbm329.workbench.controllers.editor_panel_controller import EditorPanelController
from expo_jbm329.workbench.controllers.editor_tab_manager import EditorTab, EditorTabManager, EditorTabState
from expo_jbm329.workbench.controllers.schema_controller import SchemaController
from expo_jbm329.workbench.highlighter.sql_highlighter import SqlHighlighter
from expo_jbm329.workbench.theme.themes.builtins import LIGHT_THEME
from expo_jbm329.workbench.workbench_services import wire_connection_state
from tests.controllers.test_editor_panel_controller import (
    DummyDialogService,
    DummyEditorWidget,
    DummyIconService,
    DummyThemeService,
    patch_editor_widgets,
)
from tests.test_sql_disconnect_highlighting import document_color

CONNECTIONS = ["Sales", "Finance", "Archive"]

if TYPE_CHECKING:
    from collections.abc import Callable


class FakeSchemaCache:
    """In-memory replacement for SchemaCacheManager, keyed by connection name."""

    def __init__(self) -> None:
        self.entries: dict[str, SchemaCacheEntry] = {}
        self.progress_cb = None

    def fetch_schema(self, conn: str, corr_id: str | None = None) -> SchemaCacheEntry:
        return SchemaCacheEntry(
            db_name=f"{conn}DB",
            tables=[{"schema": "main", "name": "orders"}],
            views=[{"schema": "main", "name": "recent_orders"}],
            columns={("main", "orders"): [{"COLUMN_NAME": "id", "DATA_TYPE": "INTEGER", "IS_NULLABLE": "NO"}]},
        )

    def commit_schema(
        self,
        conn: str,
        entry: SchemaCacheEntry,
        *,
        is_current: Callable[[], bool] | None = None,
        corr_id: str | None = None,
    ) -> bool:
        if is_current is not None and not is_current():
            return False
        self.entries[conn] = entry
        return True

    def is_cache_valid(self, conn: str) -> bool:
        return False

    def prefetch_columns_async(self, conn: str, corr_id: str | None = None) -> None:
        return None

    def get_cache_for(self, conn: str) -> SchemaCacheEntry | None:
        return self.entries.get(conn)

    def clear_for(self, conn: str) -> None:
        self.entries.pop(conn, None)

    def set_job_runner(self, runner: object) -> None:
        return None


class SyncAsyncOps:
    """Runs each job at once, or later when deferred, and delivers its signals like a finished background job."""

    def __init__(self) -> None:
        self.operations: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        self.defer = False

    def run_operation(self, **kwargs: Any) -> object:
        self.operations.append(kwargs)
        if self.defer:
            self.pending.append(kwargs)
        else:
            self.complete(kwargs)
        return SimpleNamespace()

    def complete_pending(self) -> None:
        pending, self.pending = self.pending, []
        for operation in pending:
            self.complete(operation)

    @staticmethod
    def complete(kwargs: dict[str, Any]) -> None:
        result = kwargs["work"]()
        stale_check = kwargs.get("stale_check")
        if stale_check is None or not stale_check():
            kwargs["on_result"](result)
        on_finished = kwargs.get("on_finished")
        if on_finished is not None:
            on_finished()


class QIconService:
    def get(self, icon_id: str) -> QIcon:
        return QIcon()


@dataclass
class Workbench:
    connections: ConnectionController
    sessions: ConnectionSessionService
    schema: SchemaController
    editor_panel: EditorPanelController
    tab_manager: EditorTabManager
    tree: SchemaTreeWidget
    close_db: MagicMock
    critical: MagicMock
    settings: SettingsService

    def node(self, name: str) -> QTreeWidgetItem:
        # The label can carry a state suffix; the node's metadata keeps the connection name.
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item is not None and item.data(0, Qt.ItemDataRole.UserRole)["name"] == name:
                return item
        msg = f"No connection node named {name}"
        raise AssertionError(msg)

    def node_names(self) -> list[str]:
        items = [self.tree.topLevelItem(index) for index in range(self.tree.topLevelItemCount())]
        return [item.data(0, Qt.ItemDataRole.UserRole)["name"] for item in items if item is not None]

    def is_connected(self, name: str) -> bool:
        node = self.node(name)
        meta = node.data(0, Qt.ItemDataRole.UserRole)
        return bool(meta["connected"]) and node.childCount() > 0

    def connect(self, name: str) -> None:
        self.schema._on_connect_requested(self.node(name))

    def disconnect(self, name: str) -> None:
        self.schema._on_disconnect_requested(self.node(name))

    def tabs_for(self, name: str) -> list[EditorTab]:
        return [tab for tab in self.tab_manager.iter_tabs() if tab.connection_name == name]

    def activate(self, connection: str) -> None:
        (tab,) = self.tabs_for(connection)
        widget = self.editor_panel._widgets[tab.tab_id]
        # Call the slot directly: currentChanged is not emitted when the widget is already current.
        self.editor_panel.on_current_tab_changed(self.editor_panel.widget().indexOf(widget))
        assert self.tab_manager.get_active_tab() is tab

    def autocomplete_objects(self, tab: EditorTab) -> list[str]:
        return list(self.editor_panel._widgets[tab.tab_id].get_autocomplete_engine().get_all_objects())

    def object_item(self, connection: str, group_index: int, object_index: int) -> QTreeWidgetItem:
        database = self.node(connection).child(0)
        assert database is not None
        group = database.child(group_index)
        assert group is not None
        item = group.child(object_index)
        assert item is not None
        return item


@pytest.fixture
def workbench(monkeypatch: pytest.MonkeyPatch) -> Workbench:
    patch_editor_widgets(monkeypatch)
    cache = FakeSchemaCache()
    close_db = MagicMock()
    sessions = ConnectionSessionService(
        close_backend=close_db,
        clear_schema=cache.clear_for,
        cancel_scope=lambda _scope: 0,
    )
    connections = ConnectionController(
        get_connection_names=lambda: CONNECTIONS,
        sessions=sessions,
    )
    tab_manager = EditorTabManager(is_connected=sessions.is_connected)
    editor_panel = EditorPanelController(
        tab_manager=tab_manager,
        tab_widget=QTabWidget(),
        icon_service=DummyIconService(),
        highlighter_theme_service=DummyThemeService(),
        get_cache_for=cache.get_cache_for,
        build_schema_dict=build_schema_dict,
        dialogs=DummyDialogService(),
    )
    editor_panel.bind_connection_provider(
        get_connections=connections.get_connection_names,
    )
    editor_panel.widget().currentChanged.connect(editor_panel.on_current_tab_changed)
    editor_panel.on_active_tab_changed(editor_panel.update_autocomplete_for_active_tab)

    tree = SchemaTreeWidget()
    critical = MagicMock()
    schema = SchemaController(
        parent_widget=QWidget(),
        tree_widget=tree,
        schema_mgr=cache,
        async_ops=SyncAsyncOps(),
        job_mgr=SimpleNamespace(cancel_scope=MagicMock()),
        create_tab_for_connection=editor_panel.create_and_activate_tab,
        insert_sql_into_tab=editor_panel.insert_sql_into_tab,
        set_status=lambda _message, _timeout: None,
        icon_service=QIconService(),
        connect_connection=connections.connect,
        refresh_connection=connections.refresh,
        disconnect_connection=connections.disconnect,
        get_current_connection=tab_manager.get_runnable_connection_for_active_tab,
        connection_state=sessions.state,
        restore_baseline_status=lambda: None,
        dialogs=SimpleNamespace(critical=critical),
        resolve_dialect=lambda _connection: SqliteDialect(),
    )
    connections.bind_schema_loader(schema.load_schema_tree)
    settings = SettingsService()
    wire_connection_state(
        connections=connections,
        editor_tab_manager=tab_manager,
        editor_panel=editor_panel,
        schema=schema,
        settings_service=settings,
    )
    schema.refresh_connections(connections.get_connection_names())
    return Workbench(connections, sessions, schema, editor_panel, tab_manager, tree, close_db, critical, settings)


def test_connecting_several_connections_keeps_each_connected(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.connect("Finance")

    assert workbench.is_connected("Sales")
    assert workbench.is_connected("Finance")
    assert [tab.state for tab in workbench.tabs_for("Finance")] == [EditorTabState.BOUND]


def set_open_editor_on_connect(workbench: Workbench, enabled: bool) -> None:
    settings = load_settings()
    object_or_empty(settings.get("workbench"))["open_editor_on_connect"] = enabled
    save_settings(settings)
    workbench.settings.reload()


def test_preference_reload_applies_to_subsequent_connections_and_resync(workbench: Workbench) -> None:
    set_open_editor_on_connect(workbench, False)
    workbench.connect("Sales")
    assert workbench.is_connected("Sales")
    assert workbench.tabs_for("Sales") == []

    workbench.connect("Sales")
    workbench.connections.refresh("Sales")
    assert workbench.tabs_for("Sales") == []

    set_open_editor_on_connect(workbench, True)
    workbench.connect("Sales")
    (sales_tab,) = workbench.tabs_for("Sales")
    workbench.connect("Sales")
    workbench.connect("Finance")
    assert workbench.tabs_for("Sales") == [sales_tab]
    assert len(workbench.tabs_for("Finance")) == 1

    set_open_editor_on_connect(workbench, False)
    workbench.connect("Archive")
    assert workbench.is_connected("Archive")
    assert workbench.tabs_for("Archive") == []
    assert workbench.tabs_for("Sales") == [sales_tab]


def test_disabled_preference_restores_existing_tab_without_changing_content(workbench: Workbench) -> None:
    workbench.connect("Sales")
    (tab,) = workbench.tabs_for("Sales")
    workbench.editor_panel.insert_sql_into_tab(tab, "SELECT 1")
    workbench.disconnect("Sales")
    set_open_editor_on_connect(workbench, False)

    workbench.connect("Sales")

    assert workbench.tabs_for("Sales") == [tab]
    assert tab.state == EditorTabState.BOUND
    assert workbench.editor_panel._widgets[tab.tab_id].get_sql_text() == "SELECT 1"
    assert workbench.autocomplete_objects(tab)


def test_disabled_preference_allows_manual_and_generated_tabs(workbench: Workbench) -> None:
    set_open_editor_on_connect(workbench, False)
    workbench.connect("Sales")
    workbench.connect("Finance")
    assert workbench.tabs_for("Sales") == []

    workbench.editor_panel.new_file()
    manual = workbench.editor_panel.get_active_tab()
    assert manual is not None
    workbench.editor_panel.bind_tab_to_connection(manual.tab_id, "Sales")
    assert manual.state == EditorTabState.BOUND

    item = workbench.object_item("Finance", group_index=0, object_index=0)
    workbench.schema._on_item_double_clicked(item)
    (generated,) = workbench.tabs_for("Finance")
    assert generated.state == EditorTabState.BOUND
    assert "SELECT" in workbench.editor_panel._widgets[generated.tab_id].get_sql_text().upper()


def test_first_schema_generated_tab_initializes_active_connection_state(
    workbench: Workbench, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_open_editor_on_connect(workbench, False)
    workbench.editor_panel._get_connection_engine = lambda _name: "sqlite"
    lint = MagicMock()
    monkeypatch.setattr(
        "expo_jbm329.workbench.controllers.editor_panel_controller.SqlLintController",
        lambda **_kwargs: lint,
    )
    run_states: list[bool] = []
    tab_changes = MagicMock()
    workbench.editor_panel.widget().currentChanged.connect(tab_changes)
    workbench.editor_panel.on_active_tab_changed(lambda: run_states.append(workbench.editor_panel.can_execute_sql()))
    workbench.connect("Sales")
    assert workbench.editor_panel.get_active_tab() is None
    assert run_states[-1] is False

    item = workbench.object_item("Sales", group_index=0, object_index=0)
    workbench.schema._on_item_double_clicked(item)

    (tab,) = workbench.tabs_for("Sales")
    widget = workbench.editor_panel.get_active_editor_widget()
    assert tab_changes.call_count == 1
    assert widget is not None
    assert workbench.editor_panel.get_active_tab() is tab
    assert tab.state is EditorTabState.BOUND
    assert run_states[-1] is True
    assert workbench.editor_panel.can_execute_sql()
    assert "SELECT" in widget.get_sql_text().upper()
    assert "orders" in workbench.autocomplete_objects(tab)
    assert widget.get_highlighter().dialect == "sqlite"
    assert widget.get_highlighter().schema_names == ({"main", "orders", "recent_orders"}, {"id"})
    lint.set_dialect.assert_called_with("sqlite")
    lint.set_schema.assert_called_with({"main": {"orders": ["id"], "recent_orders": []}})


@pytest.mark.parametrize(
    "names",
    [[*CONNECTIONS, "New"], ["Sales", "Archive"], ["Archive", "Sales", "Finance"]],
    ids=["add", "delete-other", "reorder"],
)
def test_connection_list_refresh_keeps_connected_nodes(workbench: Workbench, names: list[str]) -> None:
    workbench.connect("Sales")
    workbench.node("Sales").setExpanded(True)

    workbench.schema.refresh_connections(names)

    assert workbench.node_names() == names
    assert workbench.is_connected("Sales")
    assert workbench.node("Sales").isExpanded()
    assert not any(workbench.is_connected(name) for name in names if name != "Sales")


def test_connect_after_connection_list_refresh_shows_schema(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.schema.refresh_connections(CONNECTIONS)

    workbench.connect("Sales")

    assert workbench.is_connected("Sales")


def test_editing_connection_resets_only_that_node(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.connect("Finance")

    workbench.connections.invalidate_configuration("Finance")
    workbench.schema.refresh_connections(CONNECTIONS)

    assert not workbench.is_connected("Finance")
    assert workbench.is_connected("Sales")


def test_schema_tree_follows_owner_state_changes(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.connect("Finance")

    workbench.sessions.disconnect("Sales")
    workbench.schema.render_connection_state("Sales")
    workbench.schema.render_connection_state("Missing")

    assert workbench.node_names() == CONNECTIONS
    assert workbench.node("Sales").childCount() == 0
    assert workbench.node("Sales").data(0, Qt.ItemDataRole.UserRole)["connected"] is False
    assert workbench.is_connected("Finance")


def test_disconnect_during_schema_load_leaves_connection_disconnected(workbench: Workbench) -> None:
    cache = workbench.schema.schema_mgr
    fetch_schema = cache.fetch_schema

    def fetch_then_disconnect(conn: str, corr_id: str | None = None) -> SchemaCacheEntry:
        # The fetch runs in the background while the user disconnects.
        workbench.sessions.disconnect(conn)
        return fetch_schema(conn, corr_id=corr_id)

    cache.fetch_schema = fetch_then_disconnect

    workbench.connect("Sales")

    assert not workbench.is_connected("Sales")
    assert workbench.node("Sales").childCount() == 0
    assert not workbench.sessions.is_connected("Sales")
    assert cache.get_cache_for("Sales") is None
    assert workbench.tabs_for("Sales") == []
    workbench.critical.assert_not_called()


def test_connect_shows_connecting_until_the_schema_is_loaded(workbench: Workbench) -> None:
    async_ops = workbench.schema._async_ops
    async_ops.defer = True

    workbench.connect("Sales")

    assert workbench.sessions.state("Sales") == ConnectionState.CONNECTING
    assert workbench.node("Sales").text(0) == "Sales (connecting…)"
    assert workbench.tabs_for("Sales") == []

    async_ops.complete_pending()

    assert workbench.is_connected("Sales")
    assert workbench.node("Sales").text(0) == "Sales"
    assert [tab.state for tab in workbench.tabs_for("Sales")] == [EditorTabState.BOUND]


@pytest.mark.parametrize("open_editor", [True, False])
def test_disconnect_while_connecting_cancels_the_attempt(workbench: Workbench, open_editor: bool) -> None:
    async_ops = workbench.schema._async_ops
    set_open_editor_on_connect(workbench, open_editor)
    workbench.connect("Finance")
    async_ops.defer = True
    workbench.connect("Sales")

    workbench.disconnect("Sales")
    async_ops.complete_pending()

    assert workbench.sessions.state("Sales") == ConnectionState.DISCONNECTED
    assert workbench.node("Sales").text(0) == "Sales"
    assert workbench.node("Sales").childCount() == 0
    assert workbench.schema.schema_mgr.get_cache_for("Sales") is None
    assert workbench.tabs_for("Sales") == []
    workbench.close_db.assert_called_once_with("Sales")
    workbench.critical.assert_not_called()
    assert workbench.is_connected("Finance")


@pytest.mark.parametrize("active_tab", ["Sales", "Finance"])
def test_disconnecting_non_active_connection_marks_its_tabs_disconnected(workbench: Workbench, active_tab: str) -> None:
    workbench.connect("Sales")
    workbench.connect("Finance")
    (sales_tab,) = workbench.tabs_for("Sales")
    workbench.activate(active_tab)
    assert workbench.autocomplete_objects(sales_tab)

    workbench.disconnect("Sales")

    assert sales_tab.state == EditorTabState.DISCONNECTED
    assert workbench.autocomplete_objects(sales_tab) == []
    assert [tab.state for tab in workbench.tabs_for("Finance")] == [EditorTabState.BOUND]


def test_reconnecting_restores_tab_state_and_metadata(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.connect("Finance")
    (sales_tab,) = workbench.tabs_for("Sales")
    workbench.activate("Sales")
    workbench.disconnect("Sales")

    workbench.connect("Sales")

    assert sales_tab.state == EditorTabState.BOUND
    assert workbench.autocomplete_objects(sales_tab)


@pytest.mark.parametrize("active_connection", ["Sales", "Finance"])
def test_disconnect_clears_highlighter_schema_in_all_associated_tabs(
    workbench: Workbench, active_connection: str
) -> None:
    workbench.editor_panel._get_connection_engine = lambda name: "mysql" if name == "Sales" else "sqlite"
    workbench.connect("Sales")
    (first,) = workbench.tabs_for("Sales")
    second = workbench.editor_panel.create_tab(connection_name="Sales")
    workbench.connect("Finance")
    (other,) = workbench.tabs_for("Finance")
    for tab in (first, second, other):
        workbench.editor_panel.insert_sql_into_tab(tab, "SELECT id FROM orders")
        workbench.editor_panel.on_current_tab_changed(
            workbench.editor_panel.widget().indexOf(workbench.editor_panel._widgets[tab.tab_id])
        )
        assert workbench.editor_panel._widgets[tab.tab_id].get_highlighter().schema_names == (
            {"main", "orders", "recent_orders"},
            {"id"},
        )
    active_tab = first if active_connection == "Sales" else other
    workbench.editor_panel.on_current_tab_changed(
        workbench.editor_panel.widget().indexOf(workbench.editor_panel._widgets[active_tab.tab_id])
    )

    workbench.disconnect("Sales")

    for tab in (first, second):
        widget = workbench.editor_panel._widgets[tab.tab_id]
        assert tab.state == EditorTabState.DISCONNECTED
        assert widget.get_highlighter().dialect == "mysql"
        assert widget.get_highlighter().schema_names == (set(), set())
        assert widget.get_sql_text() == "SELECT id FROM orders"
    other_highlighter = workbench.editor_panel._widgets[other.tab_id].get_highlighter()
    assert other.state == EditorTabState.BOUND
    assert other_highlighter.dialect == "sqlite"
    assert other_highlighter.schema_names == ({"main", "orders", "recent_orders"}, {"id"})

    workbench.connect("Sales")
    for tab in (first, second):
        widget = workbench.editor_panel._widgets[tab.tab_id]
        workbench.editor_panel.on_current_tab_changed(workbench.editor_panel.widget().indexOf(widget))
        assert tab.state == EditorTabState.BOUND
        assert widget.get_highlighter().schema_names == ({"main", "orders", "recent_orders"}, {"id"})
        assert widget.get_sql_text() == "SELECT id FROM orders"


class DocumentEditorWidget(DummyEditorWidget):
    """Keep the lightweight editor harness while using a real Qt document."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document = QTextDocument(self)

    def get_document(self) -> QTextDocument:
        return self.document

    def set_sql_text(self, text: str) -> None:
        super().set_sql_text(text)
        self.document.setPlainText(text)


@pytest.mark.parametrize("active_connection", ["Sales", "Finance"])
def test_real_highlighter_follows_connection_lifecycle(
    workbench: Workbench, monkeypatch: pytest.MonkeyPatch, active_connection: str
) -> None:
    monkeypatch.setattr("expo_jbm329.workbench.controllers.editor_panel_controller.EditorWidget", DocumentEditorWidget)
    monkeypatch.setattr("expo_jbm329.workbench.controllers.editor_panel_controller.SqlHighlighter", SqlHighlighter)
    workbench.editor_panel._highlighter_theme_service.resolve_theme = lambda: LIGHT_THEME
    workbench.editor_panel._get_connection_engine = lambda name: "mysql" if name == "Sales" else "sqlite"
    workbench.connect("Sales")
    (first,) = workbench.tabs_for("Sales")
    second = workbench.editor_panel.create_tab(connection_name="Sales")
    workbench.connect("Finance")
    (other,) = workbench.tabs_for("Finance")
    for tab in (first, second, other):
        widget = workbench.editor_panel._widgets[tab.tab_id]
        text = 'SELECT id, `id`, "text" FROM `orders`' if tab is not other else 'SELECT id FROM "orders"'
        widget.set_sql_text(text)
        workbench.editor_panel.on_current_tab_changed(workbench.editor_panel.widget().indexOf(widget))
        widget.get_highlighter().rehighlight()
        assert document_color(widget.get_document(), "id") == LIGHT_THEME.column_ident

    active_tab = first if active_connection == "Sales" else other
    workbench.editor_panel.on_current_tab_changed(
        workbench.editor_panel.widget().indexOf(workbench.editor_panel._widgets[active_tab.tab_id])
    )
    workbench.disconnect("Sales")

    for tab in (first, second):
        widget = workbench.editor_panel._widgets[tab.tab_id]
        document = widget.get_document()
        assert document_color(document, "id") is None
        assert document_color(document, "`id`") is None
        assert document_color(document, "`orders`") is None
        assert document_color(document, '"text"') == LIGHT_THEME.string
        assert document_color(document, "SELECT") == LIGHT_THEME.kw
        assert widget.get_sql_text() == 'SELECT id, `id`, "text" FROM `orders`'
    other_document = workbench.editor_panel._widgets[other.tab_id].get_document()
    assert document_color(other_document, '"orders"') == LIGHT_THEME.table_ident

    workbench.connect("Sales")
    for tab in (first, second):
        widget = workbench.editor_panel._widgets[tab.tab_id]
        workbench.editor_panel.on_current_tab_changed(workbench.editor_panel.widget().indexOf(widget))
        assert document_color(widget.get_document(), "`id`") == LIGHT_THEME.column_ident
        assert document_color(widget.get_document(), "`orders`") == LIGHT_THEME.table_ident

    workbench.disconnect("Sales")
    widget = workbench.editor_panel._widgets[first.tab_id]
    workbench.editor_panel.duplicate_tab(first.tab_id)
    duplicate = workbench.editor_panel.get_active_tab()
    assert duplicate is not None
    duplicate_widget = workbench.editor_panel._widgets[duplicate.tab_id]
    duplicate_widget.get_highlighter().rehighlight()
    assert duplicate.state == EditorTabState.DISCONNECTED
    assert document_color(duplicate_widget.get_document(), "`id`") is None
    assert duplicate_widget.get_sql_text() == widget.get_sql_text()
    workbench.editor_panel.bind_tab_to_connection(first.tab_id, "Finance")
    assert first.state == EditorTabState.BOUND
    assert document_color(widget.get_document(), "`id`") == LIGHT_THEME.quoted_ident
    workbench.editor_panel.bind_tab_to_connection(first.tab_id, "Sales")
    assert first.state == EditorTabState.DISCONNECTED
    assert document_color(widget.get_document(), "`id`") is None
    workbench.editor_panel.unbind_tab(first.tab_id)
    assert first.state == EditorTabState.UNBOUND
    assert document_color(widget.get_document(), "`id`") == LIGHT_THEME.quoted_ident


def test_associating_tab_with_connected_connection_makes_it_runnable(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.connect("Finance")
    tab = workbench.editor_panel.create_tab()

    workbench.editor_panel.bind_tab_to_connection(tab.tab_id, "Sales")

    assert tab.state == EditorTabState.BOUND


def test_associating_tab_with_disconnected_connection_marks_it_disconnected(workbench: Workbench) -> None:
    workbench.connect("Sales")
    tab = workbench.editor_panel.create_tab()

    workbench.editor_panel.bind_tab_to_connection(tab.tab_id, "Finance")

    assert tab.state == EditorTabState.DISCONNECTED
    assert "(disconnected)" in workbench.tab_manager.build_tab_title(tab)


def test_run_state_follows_the_active_tab_connection(workbench: Workbench) -> None:
    run_states: list[bool] = []
    # Mirrors ExpoStudio, which enables the toolbar Run actions from this callback.
    workbench.editor_panel.on_active_tab_changed(lambda: run_states.append(workbench.editor_panel.can_execute_sql()))
    workbench.connect("Sales")
    workbench.connect("Finance")
    workbench.activate("Sales")
    assert run_states[-1] is True

    workbench.disconnect("Sales")
    assert run_states[-1] is False

    workbench.activate("Finance")
    assert run_states[-1] is True

    workbench.activate("Sales")
    workbench.connect("Sales")
    assert run_states[-1] is True


def test_refresh_does_not_reconnect_a_disconnected_tab(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.activate("Sales")
    workbench.disconnect("Sales")

    workbench.schema.refresh_current_schema()

    assert not workbench.is_connected("Sales")
    assert [tab.state for tab in workbench.tabs_for("Sales")] == [EditorTabState.DISCONNECTED]


def test_refresh_reloads_the_schema_without_opening_tabs(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.activate("Sales")
    (sales_tab,) = workbench.tabs_for("Sales")
    generation = workbench.sessions.generation("Sales")

    workbench.schema.refresh_current_schema()

    assert workbench.is_connected("Sales")
    assert workbench.tabs_for("Sales") == [sales_tab]
    assert sales_tab.state == EditorTabState.BOUND
    assert workbench.sessions.is_current("Sales", generation)
    assert workbench.schema._async_ops.operations[-1]["scope"] == "db:schema:Sales"
    workbench.critical.assert_not_called()


def test_duplicating_disconnected_tab_keeps_it_disconnected(workbench: Workbench) -> None:
    workbench.connect("Sales")
    (original,) = workbench.tabs_for("Sales")
    workbench.editor_panel.insert_sql_into_tab(original, "SELECT 1")
    workbench.disconnect("Sales")
    assert original.state == EditorTabState.DISCONNECTED

    workbench.editor_panel.duplicate_tab(original.tab_id)

    duplicate = workbench.tab_manager.get_active_tab()
    assert duplicate is not None
    assert duplicate.tab_id != original.tab_id
    assert duplicate.state == EditorTabState.DISCONNECTED


def test_failed_column_lookup_keeps_connection_open(workbench: Workbench, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_list_columns(_connection: str, _schema: str, _table: str) -> list[dict[str, str]]:
        msg = "no such table: main.orders"
        raise RuntimeError(msg)

    monkeypatch.setattr(schema_controller, "list_columns", fail_list_columns)
    workbench.connect("Sales")
    view_item = workbench.object_item("Sales", group_index=1, object_index=0)

    workbench.schema._on_item_expanded(view_item)

    workbench.close_db.assert_not_called()
    workbench.critical.assert_not_called()
    assert workbench.is_connected("Sales")
    assert [tab.state for tab in workbench.tabs_for("Sales")] == [EditorTabState.BOUND]
    error_item = view_item.child(0)
    assert error_item is not None
    assert error_item.text(0) == "(Could not load columns)"
    assert error_item.toolTip(0) == "no such table: main.orders"

    monkeypatch.setattr(schema_controller, "list_columns", lambda *_args: [{"COLUMN_NAME": "id"}])
    workbench.schema._on_item_expanded(view_item)

    assert view_item.childCount() == 1
    assert view_item.child(0).data(0, Qt.ItemDataRole.UserRole)["column"] == "id"


@pytest.mark.parametrize("open_editor", [True, False])
def test_failed_connect_is_reported_once_after_teardown(workbench: Workbench, open_editor: bool) -> None:
    set_open_editor_on_connect(workbench, open_editor)
    workbench.connect("Finance")
    states_when_reported: list[ConnectionState] = []
    workbench.critical.side_effect = lambda **_kwargs: states_when_reported.append(workbench.sessions.state("Sales"))
    workbench.schema.schema_mgr.fetch_schema = MagicMock(side_effect=ConnectionError("Login failed"))

    workbench.connect("Sales")

    assert states_when_reported == [ConnectionState.DISCONNECTED]
    assert workbench.sessions.snapshot("Sales").last_error == "Login failed"
    workbench.close_db.assert_called_once_with("Sales")
    assert not workbench.is_connected("Sales")
    assert workbench.tabs_for("Sales") == []
    assert workbench.is_connected("Finance")


def test_failed_refresh_disconnects_and_reports(workbench: Workbench) -> None:
    workbench.connect("Sales")
    workbench.activate("Sales")
    workbench.schema.schema_mgr.fetch_schema = MagicMock(side_effect=OSError("server went away"))

    workbench.schema.refresh_current_schema()

    workbench.critical.assert_called_once()
    workbench.close_db.assert_called_once_with("Sales")
    assert not workbench.is_connected("Sales")
    assert [tab.state for tab in workbench.tabs_for("Sales")] == [EditorTabState.DISCONNECTED]
