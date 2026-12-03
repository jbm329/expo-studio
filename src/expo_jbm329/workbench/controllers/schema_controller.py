"""Schema controller for managing the database schema tree.

This module provides the SchemaController class, which manages the schema tree
widget for browsing database objects. It handles tree rendering, lazy column
loading and SQL snippet generation for query building.
The controller communicates with the schema cache manager for efficient data
retrieval and supports theme changes via icon updates.
"""

from __future__ import annotations

import itertools
import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PyQt6.QtCore import QT_TR_NOOP, QPoint, Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QMenu,
    QTreeWidgetItem,
    QWidget,
)

from expo_jbm329.db.base import (
    build_select_columns_auto,
    build_select_distinct,
    build_select_star,
    get_dialect,
    list_columns,
)
from expo_jbm329.db.core.errors import TR_UNKNOWN_DATABASE_FAIL, TR_UNKNOWN_DATABASE_FAIL_HINT
from expo_jbm329.db.core.interfaces import ObjectPropertiesDialectProtocol
from expo_jbm329.db.core.object_properties import SchemaObjectIdentity, SchemaObjectKind
from expo_jbm329.db.dialects.ansi import AnsiDialect
from expo_jbm329.db.identifier_formatting import build_identifier_text
from expo_jbm329.gui.dialogs.service.qt_dialog_service import QtDialogService
from expo_jbm329.gui.gui_utils import ui_invoke
from expo_jbm329.services.connection_session_service import (
    ConnectionState,
    prefetch_job_scope,
    schema_job_scope,
)
from expo_jbm329.utils.format_utils import fmt_int
from expo_jbm329.utils.i18n_utils import translate, translate_fmt

TOP_N_DISPLAY_FORMAT_THRESHOLD = 1000

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from expo_jbm329.db.core.interfaces import DialectProtocol
    from expo_jbm329.gui.dialogs.service.dialog_service import DialogService
    from expo_jbm329.gui.widgets.schema_tree_widget import SchemaTreeWidget
    from expo_jbm329.services.job_manager import JobManager
    from expo_jbm329.services.schema_cache import SchemaCacheEntry, SchemaCacheManager
    from expo_jbm329.workbench.controllers.async_operation_controller import (
        AsyncOperationController,
    )
    from expo_jbm329.workbench.controllers.connection_controller import SchemaLoadRequest
    from expo_jbm329.workbench.controllers.editor_tab_manager import EditorTab
    from expo_jbm329.workbench.icon.icon_service import IconService


@dataclass(frozen=True, slots=True)
class _SchemaLoadFailure:
    """A schema load failure carried from the worker to the UI thread.

    Attributes:
        error: The original error, kept so it can be translated for the user.
    """

    error: Exception


class SchemaController:
    """Controller for managing the schema tree and related operations.

    This class handles schema tree rendering, lazy column loading, SQL snippet
    insertion, and autocomplete rebuild triggered by the SchemaCacheManager.
    """

    # --- i18n markers (pylupdate6-visible) -----------------------------
    TR_CONNECT = QT_TR_NOOP("Connect")
    TR_PROPERTIES = QT_TR_NOOP("Properties")
    TR_DISCONNECT = QT_TR_NOOP("Disconnect")
    TR_LOADING_SCHEMA_STATUS = QT_TR_NOOP("Loading schema…")
    TR_TABLES_GROUP = QT_TR_NOOP("Tables")
    TR_VIEWS_GROUP = QT_TR_NOOP("Views")
    TR_SCHEMA_DONE_STATUS = QT_TR_NOOP("Finished loading schema")
    TR_FAILURE = QT_TR_NOOP("Failure")
    TR_COULD_NOT_LOAD_SCHEMA = QT_TR_NOOP("Could not load schema. \n\n{error}")
    TR_FAILED_TO_LOAD_SCHEMA_STATUS = QT_TR_NOOP("Failed to load schema")
    TR_COLUMNS_PLACEHOLDER = QT_TR_NOOP("(Columns …)")
    TR_COLUMNS_LOAD_FAILED = QT_TR_NOOP("(Could not load columns)")
    TR_PRELOADING_SCHEMA_STATUS = QT_TR_NOOP("Preloading schema… {done}/{total}")
    TR_CONNECTING_NODE = QT_TR_NOOP("{connection} (connecting…)")

    @staticmethod
    def _tr(text: str) -> str:
        return translate("SchemaController", text)

    __slots__ = (
        "__weakref__",
        "_async_ops",
        "_connect_connection",
        "_connection_state",
        "_create_tab_for_connection",
        "_dialogs",
        "_disconnect_connection",
        "_gen_top_n",
        "_gen_top_n_default",
        "_get_conn_name",
        "_get_current_connection",
        "_icon_service",
        "_insert_sql_into_tab",
        "_job_mgr",
        "_load_sequence",
        "_load_tokens",
        "_logger",
        "_open_object_properties",
        "_parent",
        "_refresh_connection",
        "_resolve_dialect",
        "_restore_baseline_status",
        "_schema_mgr",
        "_set_autocomplete_schema",
        "_set_status",
        "_tree",
    )

    def __init__(
        self,
        *,
        parent_widget: QWidget,
        tree_widget: SchemaTreeWidget,
        schema_mgr: SchemaCacheManager,
        async_ops: AsyncOperationController,
        job_mgr: JobManager,
        create_tab_for_connection: Callable[[str], EditorTab],
        insert_sql_into_tab: Callable[[EditorTab, str], None],
        set_status: Callable[[str, int | None], None],
        icon_service: IconService,
        get_current_connection: Callable[[], str | None],
        connection_state: Callable[[str], ConnectionState],
        connect_connection: Callable[[str, Callable[[Exception], None]], None],
        refresh_connection: Callable[[str, Callable[[Exception], None]], None],
        disconnect_connection: Callable[[str], None],
        restore_baseline_status: Callable[[], None],
        dialogs: DialogService | None = None,
        resolve_dialect: Callable[[str], DialectProtocol] | None = None,
        logger: logging.Logger | None = None,
        open_object_properties: Callable[[str, SchemaObjectIdentity], object] | None = None,
    ) -> None:
        """Initialize the SchemaController.

        Args:
            parent_widget: The parent widget.
            tree_widget: The tree widget for the schema.
            schema_mgr: The schema cache manager.
            async_ops: The async operation controller.
            job_mgr: The job manager.
            create_tab_for_connection: Callback to activate a tab for a connection.
            insert_sql_into_tab: Callback to insert SQL into a tab.
            set_status: Callback to set status.
            icon_service: Service for icons.
            get_current_connection: Callback to get current connection.
            connection_state: Query returning the connection owner's state for
                a connection. Connection nodes render from it.
            connect_connection: Starts connecting a connection; the second
                argument is called with the error if the attempt fails.
            refresh_connection: Starts reloading a connected connection's
                schema; the second argument is called with the error after a
                failed reload has disconnected the connection.
            disconnect_connection: Callback to disconnect a connection.
            restore_baseline_status: Callback to restore baseline status.
            dialogs: Dialog service, defaults to QtDialogService.
            resolve_dialect: Callback resolving the SQL dialect for a connection,
                defaults to ``db.base.get_dialect``.
            logger: Optional logger.
            open_object_properties: Injected action for read-only catalog inspection.
        """
        self._parent = parent_widget
        self._open_object_properties = open_object_properties
        self._tree = tree_widget
        self._schema_mgr = schema_mgr
        self._async_ops = async_ops
        self._job_mgr = job_mgr
        self._create_tab_for_connection = create_tab_for_connection
        self._insert_sql_into_tab = insert_sql_into_tab
        self._set_status = set_status
        self._icon_service = icon_service
        self._get_current_connection = get_current_connection
        self._connection_state = connection_state
        self._connect_connection = connect_connection
        self._refresh_connection = refresh_connection
        self._disconnect_connection = disconnect_connection
        # Each schema load takes a token; only the latest load per connection may show its result.
        self._load_sequence = itertools.count(1)
        self._load_tokens: dict[str, int] = {}
        self._restore_baseline_status = restore_baseline_status
        self._dialogs = dialogs if dialogs is not None else QtDialogService()
        self._resolve_dialect = resolve_dialect if resolve_dialect is not None else get_dialect
        self._gen_top_n_default = 1000
        self._gen_top_n: int = self._gen_top_n_default
        self._logger = logger if logger is not None else logging.getLogger("applogger.ui")

        # Tree events
        self._tree.customContextMenuRequested.connect(self._on_context_menu)
        self._tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self._tree.itemExpanded.connect(self._on_item_expanded)
        self._tree.set_drag_text_provider(self.build_drag_text)

        # Bind schema manager callbacks after initialization to ensure all dependencies are set up
        self._bind_schema_manager_callbacks()

    # ==================================================================
    # Properties (read only, clean public API)
    # ==================================================================
    @property
    def schema_mgr(self) -> SchemaCacheManager:
        """Get the schema manager."""
        return self._schema_mgr

    # ==================================================================
    # Async helpers
    # ==================================================================
    def _bind_schema_manager_callbacks(self) -> None:
        """Bind SchemaCacheManager callbacks owned by SchemaController."""
        self._schema_mgr.progress_cb = self.on_schema_progress
        self._schema_mgr.set_job_runner(self._run_schema_prefetch_job)

        self._logger.debug("SchemaController: schema manager callbacks bound.")

    def _run_schema_prefetch_job(
        self,
        parent: object,
        fn: Callable[..., object],
        *args: object,
        started_msg: str = "",
        corr_id: str | None = None,
        connection_name: str,
    ) -> object:
        """Run schema prefetch work through AsyncOperationController.

        SchemaCacheManager owns worker result/error signal handling, so this
        adapter only returns the job handle. Result/error callbacks here are
        intentionally no-ops to avoid duplicate handling. The job runs in the
        connection's prefetch scope, which the connection owner cancels on
        every teardown.
        """
        _ = parent

        if corr_id is None:
            corr_id = uuid.uuid4().hex

        scope = prefetch_job_scope(connection_name)

        def _work(
            *,
            progress_cb: object = None,
            cancel_cb: Callable[[], bool] | None = None,
            job_id: str | None = None,
            job_scope: str | None = None,
            **extra_context: object,
        ) -> object:
            _ = progress_cb, job_id, job_scope, extra_context
            if cancel_cb and cancel_cb():
                return None

            return fn(*args)

        self._logger.debug(
            "SchemaController: scheduling schema prefetch job (scope=%s, corr=%s).",
            scope,
            corr_id,
        )

        return self._async_ops.run_operation(
            runner="thread",
            work=_work,
            on_result=lambda _payload: None,
            on_error=lambda _err: None,
            busy_message=started_msg,
            scope=scope,
            operation_name=started_msg or "schema prefetch",
            show_overlay=False,
            indeterminate=True,
            cancelable=True,
            foreground=False,
            show_status_progress=False,
            show_started_in_status=False,
            suppress_error_dialog=True,
            corr_id=corr_id,
        )

    # ==================================================================
    # Settings
    # ==================================================================

    def reload_settings(self, settings: dict[str, object]) -> None:
        """Reload settings for the SchemaController.

        Synchronizes with updated global settings, controlling TOP_N.

        Args:
            settings: The settings dictionary.
        """
        try:
            editor = settings.get("workbench", {})
            if not isinstance(editor, dict):
                editor = {}
            gen_top_n = int(editor.get("gen_top_n", self._gen_top_n_default))

            if gen_top_n < 0:  # Allow 0, reject only negative
                gen_top_n = self._gen_top_n_default

            self._gen_top_n = gen_top_n
            self._logger.info("SchemaController: settings reloaded (gen_top_n=%s).", self._gen_top_n)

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
            self._logger.exception("SchemaController: failed to reload settings")

    def update_icons(self) -> None:
        """Update icons in the schema tree for theme changes.

        Walks the tree and reapplies icons based on item metadata.
        """
        if self._tree.topLevelItemCount() == 0:
            return

        self._logger.debug("SchemaController: icons refreshed due to theme change.")

        def apply_icon(item_x: QTreeWidgetItem) -> None:
            meta = item_x.data(0, Qt.ItemDataRole.UserRole)

            if isinstance(meta, dict):
                t = meta.get("type")

                if t == "connection":
                    connected = meta.get("connected", False)
                    icon_id = "connected" if connected else "disconnected"
                    item_x.setIcon(0, self._icon_service.get(icon_id))

                elif t == "database":
                    item_x.setIcon(0, self._icon_service.get("database"))
                elif t == "group":
                    item_x.setIcon(0, self._icon_service.get("folder"))
                elif t in ("table", "view"):
                    item_x.setIcon(0, self._icon_service.get(t))
                elif t == "column":
                    item_x.setIcon(0, self._icon_service.get("column"))

            for item_no in range(item_x.childCount()):
                child = item_x.child(item_no)
                if child is not None:
                    apply_icon(child)

        for item_top_no in range(self._tree.topLevelItemCount()):
            item = self._tree.topLevelItem(item_top_no)
            if item is not None:
                apply_icon(item)
        self._tree.repaint()

    # ==================================================================
    # Connections
    # ==================================================================
    def _sync_connection_nodes(self, connection_names: list[str]) -> None:
        """Synchronize top-level connection nodes with the configured connections.

        Existing nodes keep their schema children and expansion, so editing the
        connection list does not make other connections look disconnected.
        Nodes for removed connections are dropped, new connections are added,
        the configured order is applied and every node is rendered from the
        connection owner's state.

        Args:
            connection_names: Configured connection names in display order.
        """
        existing = self._connection_nodes_by_name()
        wanted = set(connection_names)

        for name, item in existing.items():
            if name not in wanted:
                self._tree.takeTopLevelItem(self._tree.indexOfTopLevelItem(item))

        for position, name in enumerate(connection_names):
            node = existing.get(name)
            if node is None:
                self._tree.insertTopLevelItem(position, self._create_connection_node(name))
                continue

            current = self._tree.indexOfTopLevelItem(node)
            if current != position:
                expanded = node.isExpanded()
                self._tree.takeTopLevelItem(current)
                self._tree.insertTopLevelItem(position, node)
                node.setExpanded(expanded)
            self._render_connection_node(node, name)

    def _create_connection_node(self, name: str) -> QTreeWidgetItem:
        """Create a top-level node for a connection, rendered from the owner's state.

        Args:
            name: The connection name.

        Returns:
            The new tree item.
        """
        item = QTreeWidgetItem([name])
        item.setData(
            0,
            Qt.ItemDataRole.UserRole,
            {
                "type": "connection",
                "name": name,
                "connected": False,
            },
        )
        item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)
        self._render_connection_node(item, name)
        return item

    def _connection_nodes_by_name(self) -> dict[str, QTreeWidgetItem]:
        """Return the top-level connection nodes keyed by connection name."""
        nodes: dict[str, QTreeWidgetItem] = {}
        for index in range(self._tree.topLevelItemCount()):
            item = self._tree.topLevelItem(index)
            if item is None:
                continue
            meta = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(meta, dict) and meta.get("type") == "connection" and isinstance(meta.get("name"), str):
                nodes[meta["name"]] = item
        return nodes

    def _find_connection_node(self, connection_name: str) -> QTreeWidgetItem | None:
        """Return the top-level node for a connection, if it exists."""
        return self._connection_nodes_by_name().get(connection_name)

    def _render_connection_node(self, item: QTreeWidgetItem, connection_name: str) -> None:
        """Render a connection node's state, label, icon and font from the connection owner.

        This is the only place that decides how a connection node shows its
        state. A connecting node is labeled as connecting. A disconnected node
        also drops its schema children and resets expansion; a connecting or
        connected node keeps the children the schema load created.

        Args:
            item: The top-level connection node.
            connection_name: The connection the node represents.
        """
        state = self._connection_state(connection_name)
        connected = state == ConnectionState.CONNECTED

        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(meta, dict):
            item.setData(
                0,
                Qt.ItemDataRole.UserRole,
                {**meta, "connected": connected},
            )
        if state == ConnectionState.CONNECTING:
            item.setText(0, translate_fmt("SchemaController", self.TR_CONNECTING_NODE, connection=connection_name))
        else:
            item.setText(0, connection_name)
        item.setIcon(0, self._icon_service.get("connected" if connected else "disconnected"))

        font = item.font(0)
        font.setBold(connected)
        item.setFont(0, font)

        if state == ConnectionState.DISCONNECTED:
            item.takeChildren()
            item.setExpanded(False)

    def render_connection_state(self, connection_name: str) -> None:
        """Render a connection node after the connection owner changed its state.

        Only the named connection's node changes; other connection nodes keep
        their state. Calling this repeatedly, or for a connection without a
        node, is harmless.

        Args:
            connection_name: The connection whose state changed.
        """
        item = self._find_connection_node(connection_name)
        if item is None:
            return

        self._logger.debug("SchemaController: rendering connection node (conn=%s)", connection_name)
        self._render_connection_node(item, connection_name)

    # ==================================================================
    # Refresh connections
    # ==================================================================
    def refresh_connections(self, connection_names: list[str]) -> None:
        """Refresh the schema tree connection nodes.

        This is the single public entry point for updating the list of
        connection nodes in the schema tree. Each node shows the state the
        connection owner reports; ``render_connection_state`` follows later
        state changes.

        Args:
            connection_names: Configured connection names in display order.
        """
        self._logger.debug(
            "SchemaController: refreshing schema connections (count=%s)",
            fmt_int(len(connection_names)),
        )
        self._sync_connection_nodes(connection_names)

    # ==================================================================
    # Load & refresh schema
    # ==================================================================
    def load_schema_tree(self, request: SchemaLoadRequest) -> None:
        """Load and show a connection's schema without blocking the window.

        A valid cached schema is shown at once. Otherwise the database is
        queried in the request's job scope, and the result is stored and shown
        on the UI thread. Exactly one of the request's callbacks runs, unless
        the request becomes stale or a newer load for the same connection
        supersedes it first; such results are discarded.

        Args:
            request: The load to start.
        """
        connection_name = request.connection_name
        corr_id = uuid.uuid4().hex
        token = next(self._load_sequence)
        self._load_tokens[connection_name] = token

        def is_stale() -> bool:
            return self._load_tokens.get(connection_name) != token or not request.is_current()

        self._logger.info(
            "SchemaController: loading schema (conn=%s, force_refresh=%s, scope=%s, corr=%s)",
            connection_name,
            request.force_refresh,
            request.scope,
            corr_id,
        )

        if request.force_refresh:
            self._schema_mgr.clear_for(connection_name)
        elif self._schema_mgr.is_cache_valid(connection_name):
            cached = self._schema_mgr.get_cache_for(connection_name)
            if cached is not None:
                self._show_schema(connection_name, cached, corr_id)
                request.on_loaded()
                return

        self._set_status(self._tr(self.TR_LOADING_SCHEMA_STATUS), 1500)
        handled = False

        def work(
            *, cancel_cb: Callable[[], bool] | None = None, **_context: object
        ) -> SchemaCacheEntry | _SchemaLoadFailure | None:
            if cancel_cb is not None and cancel_cb():
                return None
            try:
                return self._schema_mgr.fetch_schema(connection_name, corr_id=corr_id)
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
                # Returned instead of raised so the UI thread can translate the original database error.
                self._logger.exception(
                    "SchemaController: schema load failed (conn=%s, corr=%s)", connection_name, corr_id
                )
                return _SchemaLoadFailure(exc)

        def on_result(outcome: SchemaCacheEntry | _SchemaLoadFailure | None) -> None:
            nonlocal handled
            if outcome is None:
                request.on_failed(self._unexpected_load_error())
            elif isinstance(outcome, _SchemaLoadFailure):
                request.on_failed(outcome.error)
            elif self._schema_mgr.commit_schema(
                connection_name, outcome, is_current=lambda: not is_stale(), corr_id=corr_id
            ):
                self._show_schema(connection_name, outcome, corr_id)
                request.on_loaded()
            # Set last so a raising handler still lets on_finished end the load.
            handled = True

        def on_error(_traceback: str) -> None:
            nonlocal handled
            handled = True
            if not is_stale():
                request.on_failed(self._unexpected_load_error())

        def on_finished() -> None:
            # A job that ends without a result must not leave the connection loading forever.
            if not handled and not is_stale():
                request.on_failed(self._unexpected_load_error())

        self._async_ops.run_operation(
            runner="thread",
            work=work,
            on_result=on_result,
            on_error=on_error,
            on_finished=on_finished,
            stale_check=is_stale,
            busy_message=self._tr(self.TR_LOADING_SCHEMA_STATUS),
            operation_name=self._tr(self.TR_LOADING_SCHEMA_STATUS),
            scope=request.scope,
            show_overlay=False,
            indeterminate=True,
            cancelable=True,
            foreground=False,
            show_status_progress=False,
            show_started_in_status=False,
            suppress_error_dialog=True,
            corr_id=corr_id,
        )

    def _show_schema(self, connection_name: str, entry: SchemaCacheEntry, corr_id: str) -> None:
        """Replace a connection node's children with a loaded schema and start column prefetch.

        Node state follows the connection owner; the schema only adds children.

        Args:
            connection_name: The connection whose schema was loaded.
            entry: The loaded schema.
            corr_id: The correlation ID of the load.
        """
        root_item = self._find_connection_node(connection_name)
        if root_item is None:
            return

        root_item.takeChildren()

        meta = root_item.data(0, Qt.ItemDataRole.UserRole)
        root_item.setData(0, Qt.ItemDataRole.UserRole, {**meta, "db_name": entry.db_name})

        db_item = QTreeWidgetItem([entry.db_name])
        db_item.setData(
            0,
            Qt.ItemDataRole.UserRole,
            {"type": "database", "name": entry.db_name},
        )
        db_item.setIcon(0, self._icon_service.get("database"))
        root_item.addChild(db_item)

        tables_group = self._create_group_item(self._tr(self.TR_TABLES_GROUP), "tables")
        views_group = self._create_group_item(self._tr(self.TR_VIEWS_GROUP), "views")
        db_item.addChildren([tables_group, views_group])

        for tbl in entry.tables:
            tables_group.addChild(self._create_object_item("table", tbl["schema"], tbl["name"]))

        for vw in entry.views:
            views_group.addChild(self._create_object_item("view", vw["schema"], vw["name"]))

        self._tree.expandItem(root_item)

        self._logger.debug(
            "SchemaController: prefetch columns async requested (conn=%s, corr=%s).", connection_name, corr_id
        )
        self._schema_mgr.prefetch_columns_async(connection_name, corr_id=corr_id)

        self._set_status(self._tr(self.TR_SCHEMA_DONE_STATUS), 4000)
        self._logger.info(
            "SchemaController: schema loaded (conn=%s, db=%s, tables=%s, views=%s, corr=%s)",
            connection_name,
            entry.db_name,
            fmt_int(len(entry.tables)),
            fmt_int(len(entry.views)),
            corr_id,
        )

    @staticmethod
    def _unexpected_load_error() -> RuntimeError:
        """Return the failure reported when a schema job ended without a usable result."""
        return RuntimeError(f"{TR_UNKNOWN_DATABASE_FAIL}\n\n{TR_UNKNOWN_DATABASE_FAIL_HINT}")

    def refresh_current_schema(self) -> None:
        """Reload the schema of the active tab's connection in the background.

        This is the public entry point used by UI actions such as toolbar refresh.
        A failed reload disconnects the connection before the error is shown,
        because its schema browser and autocomplete can no longer be trusted.
        """
        conn = self._get_current_connection()

        if not conn:
            self._logger.debug("SchemaController: refresh skipped (no active connection)")
            return

        self._logger.info("SchemaController: refresh requested (conn=%s)", conn)

        # The reload replaces this connection's schema; its pending background work is obsolete.
        for scope in (schema_job_scope(conn), prefetch_job_scope(conn)):
            self._job_mgr.cancel_scope(scope)

        self._refresh_connection(conn, lambda error: self._report_schema_error(error, conn))

    # ==================================================================
    # Tree builders
    # ==================================================================
    def _create_group_item(self, title: str, group_type: str) -> QTreeWidgetItem:
        """Create a group item for the tree.

        Args:
            title: The title of the group.
            group_type: The type of the group.

        Returns:
            QTreeWidgetItem: The created item.
        """
        item = QTreeWidgetItem([title])
        item.setData(0, Qt.ItemDataRole.UserRole, {"type": "group", "group": group_type})
        item.setIcon(0, self._icon_service.get("folder"))
        return item

    def _create_object_item(self, obj_type: str, schema: str, name: str) -> QTreeWidgetItem:
        """Create an object item for the tree.

        Args:
            obj_type: The type of the object.
            schema: The schema name.
            name: The object name.

        Returns:
            QTreeWidgetItem: The created item.
        """
        item = QTreeWidgetItem([f"{schema}.{name}"])
        item.setData(
            0,
            Qt.ItemDataRole.UserRole,
            {"type": obj_type, "schema": schema, "name": name},
        )
        item.setIcon(0, self._icon_service.get(obj_type))
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsDragEnabled)

        # Lazy-load placeholder
        placeholder = QTreeWidgetItem([self._tr(self.TR_COLUMNS_PLACEHOLDER)])
        placeholder.setData(0, Qt.ItemDataRole.UserRole, {"type": "placeholder", "kind": "columns"})
        item.addChild(placeholder)

        return item

    # ==================================================================
    # Lazy loading of columns
    # ==================================================================
    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        """Handle item expansion for lazy loading columns."""
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(meta, dict) or meta.get("type") not in {"table", "view"}:
            return

        # Already expanded?
        if item.childCount() == 0:
            return

        first_child = item.child(0)
        if first_child is None:
            return

        child_meta = first_child.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(child_meta, dict) or child_meta.get("type") != "placeholder":
            self._logger.debug(
                "SchemaController: item expanded ignored (already loaded) (obj=%s.%s)",
                meta.get("schema"),
                meta.get("name"),
            )
            return

        item.takeChild(0)

        schema_name = meta["schema"]
        table_name = meta["name"]

        conn = self._resolve_connection_for_item(item)
        if not conn:
            return

        # Try cache first
        entry = self._schema_mgr.get_cache_for(conn)

        cols: list[dict[str, str]] | None = entry.columns.get((schema_name, table_name)) if entry else None

        if cols is not None:
            self._logger.debug(
                "SchemaController: lazy-load columns from cache (conn=%s, obj=%s.%s, count=%s)",
                conn,
                schema_name,
                table_name,
                fmt_int(len(cols)),
            )
        else:
            self._logger.debug(
                "SchemaController: lazy-load columns from DB (conn=%s, obj=%s.%s)", conn, schema_name, table_name
            )
            try:
                cols = list_columns(conn, schema_name, table_name) or []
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
            ) as e:
                # One object's metadata failure must not end the connection.
                self._logger.warning(
                    "SchemaController: column load failed (conn=%s, obj=%s.%s): %s", conn, schema_name, table_name, e
                )
                item.addChild(self._create_column_error_item(e))
                return

            if entry:
                entry.columns[(schema_name, table_name)] = cols

        for col in cols:
            colname = col["COLUMN_NAME"]
            dtype = col.get("DATA_TYPE", "")
            nullable = col.get("IS_NULLABLE", "YES")
            txt = f"{colname}  ({dtype}, {'NULL' if nullable == 'YES' else 'NOT NULL'})"

            child = QTreeWidgetItem([txt])
            child.setData(
                0,
                Qt.ItemDataRole.UserRole,
                {
                    "type": "column",
                    "schema": schema_name,
                    "table": table_name,
                    "column": colname,
                    "datatype": dtype,
                    "nullable": nullable,
                },
            )
            child.setIcon(0, self._icon_service.get("column"))
            child.setFlags(child.flags() | Qt.ItemFlag.ItemIsDragEnabled)
            item.addChild(child)

    def _create_column_error_item(self, error: Exception) -> QTreeWidgetItem:
        """Create the child shown when a table's or view's columns failed to load.

        The child is a columns placeholder, so expanding the object again retries.

        Args:
            error: The failure raised while loading the columns.

        Returns:
            The error child item, with the database error as its tooltip.
        """
        item = QTreeWidgetItem([self._tr(self.TR_COLUMNS_LOAD_FAILED)])
        item.setData(0, Qt.ItemDataRole.UserRole, {"type": "placeholder", "kind": "columns", "error": True})
        item.setToolTip(0, self._translate_db_error(error))
        return item

    # ==================================================================
    # Handlers
    # ==================================================================
    def _on_connect_requested(self, item: QTreeWidgetItem) -> None:
        """Handle connect request for a connection node.

        Args:
            item (QTreeWidgetItem): The item representing the connection in the schema tree.
        """
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(meta, dict):
            return

        self._logger.info(
            "SchemaController: connect requested (connection=%s)",
            meta.get("name"),
        )

        name = meta.get("name")
        if not name:
            return

        connection_name = str(name)
        try:
            self._connect_connection(connection_name, lambda error: self._report_schema_error(error, connection_name))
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
            # A connect refused before it started, for example during shutdown, changes no state.
            self._report_schema_error(exc, connection_name)

    def _on_disconnect_requested(self, item: QTreeWidgetItem) -> None:
        """Handle disconnect request for a connection node.

        The connection owner's state change re-renders the node, which drops
        its schema children. Never touch `item` after calling
        _disconnect_connection().
        """
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(meta, dict):
            return

        self._logger.info(
            "SchemaController: disconnect requested (connection=%s)",
            meta.get("name"),
        )

        name = meta.get("name")
        if not isinstance(name, str):
            return

        self._disconnect_connection(name)

    # ==================================================================
    # Context menu
    # ==================================================================
    def _on_connection_context_menu(self, item: QTreeWidgetItem, meta: dict[str, object], pos: QPoint) -> None:
        name_obj = meta.get("name")
        if not isinstance(name_obj, str):
            return
        name = name_obj
        # A connecting connection offers Disconnect, which cancels the attempt.
        is_open = self._connection_state(name) != ConnectionState.DISCONNECTED

        self._logger.debug(
            "SchemaController: context menu requested (type=%s, obj=%s, open=%s)",
            meta.get("type"),
            name,
            is_open,
        )

        menu = QMenu(self._parent)
        header = QAction(name, menu)
        menu.addAction(header)
        header.setEnabled(False)
        menu.addSeparator()

        viewport = self._tree.viewport()
        if viewport is None:
            return

        if is_open:
            act_disconnect = menu.addAction(self._tr(self.TR_DISCONNECT))
            chosen = menu.exec(viewport.mapToGlobal(pos))
            if chosen == act_disconnect:
                self._logger.debug("SchemaController: disconnect requested (conn=%s)", name)
                self._on_disconnect_requested(item)
        else:
            act_connect = menu.addAction(self._tr(self.TR_CONNECT))
            chosen = menu.exec(viewport.mapToGlobal(pos))
            if chosen == act_connect:
                self._logger.debug("SchemaController: connect requested (conn=%s)", name)
                self._on_connect_requested(item)

    def _on_column_context_menu(self, item: QTreeWidgetItem, meta: dict[str, object], pos: QPoint) -> None:
        """Handle context menu request for a column node."""
        name_obj = meta.get("column")
        if not isinstance(name_obj, str) or not name_obj:
            return
        name = name_obj

        self._logger.debug(
            "SchemaController: context menu requested (type=%s, obj=%s.%s.%s)",
            meta.get("type"),
            meta.get("schema"),
            meta.get("table"),
            name,
        )

        menu = QMenu(self._parent)
        header = QAction(name, menu)
        menu.addAction(header)
        header.setEnabled(False)

        menu.addSeparator()

        act_distinct = QAction("SELECT DISTINCT", menu)
        menu.addAction(act_distinct)

        viewport = self._tree.viewport()
        if viewport is None:
            return
        chosen = menu.exec(viewport.mapToGlobal(pos))

        if not chosen:
            return

        if chosen == act_distinct:
            self._insert_select_distinct(item, meta)

    def _on_context_menu(self, pos: QPoint) -> None:
        """Handle context menu request."""
        item = self._tree.itemAt(pos)
        if not item:
            return

        meta = item.data(0, Qt.ItemDataRole.UserRole)

        if not isinstance(meta, dict):
            return

        meta_type = meta.get("type")

        if meta_type in ("database", "group"):
            return

        if meta_type == "column":
            self._on_column_context_menu(item, meta, pos)
            return

        name = meta.get("name")
        if not isinstance(name, str) or not name:
            return

        if meta_type == "connection":
            self._on_connection_context_menu(item, meta, pos)
            return

        self._logger.debug(
            "SchemaController: context menu requested (type=%s, obj=%s.%s)",
            meta.get("type"),
            meta.get("schema"),
            meta.get("name"),
        )

        menu = QMenu(self._parent)
        header = QAction(name, menu)
        menu.addAction(header)
        header.setEnabled(False)
        menu.addSeparator()
        labels = self._select_menu_labels(self._dialect_for_item(item))
        act_star = menu.addAction(labels[0])
        act_cols = menu.addAction(labels[1])
        act_cols_schema = menu.addAction(labels[2])
        act_properties = None
        if (
            meta_type in {"table", "view"}
            and self._open_object_properties is not None
            and isinstance(self._dialect_for_item(item), ObjectPropertiesDialectProtocol)
        ):
            menu.addSeparator()
            act_properties = menu.addAction(self._tr(self.TR_PROPERTIES))

        viewport = self._tree.viewport()
        if viewport is None:
            return
        chosen = menu.exec(viewport.mapToGlobal(pos))
        if not chosen:
            return

        if act_properties is not None and chosen == act_properties:
            connection = self._resolve_connection_for_item(item)
            schema = meta.get("schema")
            if connection is not None and isinstance(schema, str) and self._open_object_properties is not None:
                self._open_object_properties(
                    connection,
                    SchemaObjectIdentity(
                        schema, name, SchemaObjectKind.TABLE if meta_type == "table" else SchemaObjectKind.VIEW
                    ),
                )
        elif chosen == act_star:
            self._logger.debug(
                "SchemaController: context menu choice: SELECT * (obj=%s.%s)", meta.get("schema"), meta.get("name")
            )
            self._insert_select_star(item, meta)
        elif chosen == act_cols:
            self._logger.debug(
                "SchemaController: context menu choice: SELECT columns (obj=%s.%s)",
                meta.get("schema"),
                meta.get("name"),
            )
            self._insert_select_columns(item, meta, with_schema=False)
        elif chosen == act_cols_schema:
            self._logger.debug(
                "SchemaController: context menu choice: SELECT columns with schema (obj=%s.%s)",
                meta.get("schema"),
                meta.get("name"),
            )
            self._insert_select_columns(item, meta, with_schema=True)

    # ==================================================================
    # Error & state
    # ==================================================================

    def _report_schema_error(self, error: Exception, connection_name: str) -> None:
        """Show a failed schema load to the user.

        Callers report only after the connection owner has committed any
        teardown, so this never changes connection state.

        Args:
            error: The failure raised while loading the schema.
            connection_name: The connection whose schema failed to load.
        """
        self._logger.info("SchemaController: reporting schema failure (conn=%s)", connection_name)
        text = translate_fmt("SchemaController", self.TR_COULD_NOT_LOAD_SCHEMA, error=self._translate_db_error(error))
        self._dialogs.critical(parent=self._parent, title=self._tr(self.TR_FAILURE), text=text)
        self._set_status(self._tr(self.TR_FAILED_TO_LOAD_SCHEMA_STATUS), 6000)

    @staticmethod
    def _translate_db_error(error: Exception) -> str:
        """Translate a database error message, including an optional hint.

        Args:
            error: The database failure; ``db.service`` may append a hint after a blank line.

        Returns:
            The translated message for the UI.
        """
        raw_err = str(error)
        if "\n\n" in raw_err:
            message, hint = raw_err.split("\n\n", 1)
            return f"{translate('DbErrors', message)}\n\n{translate('DbErrors', hint)}"
        return translate("DbErrors", raw_err)

    # ==================================================================
    # Double-click
    # ==================================================================

    def _on_item_double_clicked(self, item: QTreeWidgetItem) -> None:
        """Handle item double-click."""
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(meta, dict):
            return

        node_type = meta.get("type")

        if node_type not in {"table", "view", "column"}:
            return

        if node_type == "column":
            self._insert_select_distinct(item, meta)

        else:
            self._logger.debug(
                "SchemaController: double-click object (type=%s, obj=%s.%s)",
                meta.get("type"),
                meta.get("schema"),
                meta.get("name"),
            )
            self._insert_select_columns(item, meta, with_schema=False)

    # ==================================================================
    # SQL generation
    # ==================================================================
    def _insert_select_distinct(self, item: QTreeWidgetItem, meta: dict[str, object]) -> None:
        """Insert SELECT DISTINCT statement into tab."""
        schema = meta.get("schema")
        table = meta.get("table")
        column = meta.get("column")
        if not isinstance(schema, str) or not isinstance(table, str) or not isinstance(column, str):
            return

        self._logger.debug(
            "SchemaController: insert select distinct values requested (obj=%s.%s, col=%s)", schema, table, column
        )

        conn = self._resolve_connection_for_item(item)
        if not conn:
            return

        tab = self._create_tab_for_connection(conn)

        if not tab:
            return

        sql = build_select_distinct(conn, schema, table, column)

        self._insert_sql_into_tab(tab, sql)

    def _insert_select_star(self, item: QTreeWidgetItem, meta: dict[str, object]) -> None:
        """Insert SELECT * SQL snippet."""
        schema = meta.get("schema")
        name = meta.get("name")
        if not isinstance(schema, str) or not isinstance(name, str):
            return

        conn = self._resolve_connection_for_item(item)

        if not conn:
            return

        tab = self._create_tab_for_connection(conn)

        if not tab:
            return

        top_label = self._gen_top_n if self._gen_top_n != 0 else "no limit"
        self._logger.debug(
            "SchemaController: generating SELECT * (conn=%s, obj=%s.%s, top_n=%s)",
            conn,
            schema,
            name,
            top_label,
        )

        sql = build_select_star(conn, schema, name, top_n=self._gen_top_n)

        self._insert_sql_into_tab(tab, sql)

    def _insert_select_columns(self, item: QTreeWidgetItem, meta: dict[str, object], with_schema: bool) -> None:
        """Insert SELECT columns SQL snippet.

        Args:
            item: The tree item for which to generate SQL.
            meta: Metadata dictionary.
            with_schema: Whether to include schema in SQL.
        """
        corr_id = uuid.uuid4().hex
        schema = meta.get("schema")
        name = meta.get("name")
        if not isinstance(schema, str) or not isinstance(name, str):
            return

        conn = self._resolve_connection_for_item(item)

        if not conn:
            return

        tab = self._create_tab_for_connection(conn)

        if not tab:
            return

        top_label = self._gen_top_n if self._gen_top_n != 0 else "no limit"
        self._logger.debug(
            "SchemaController: generating SELECT columns (conn=%s, obj=%s.%s, top_n=%s, with_schema=%s, corr=%s)",
            conn,
            schema,
            name,
            top_label,
            with_schema,
            corr_id,
        )
        sql = build_select_columns_auto(
            conn,
            schema,
            name,
            top_n=self._gen_top_n,
            with_schema=with_schema,
            corr_id=corr_id,
        )

        self._insert_sql_into_tab(tab, sql)

    def _select_menu_labels(self, dialect: DialectProtocol) -> tuple[str, str, str]:
        """Return context menu labels for the SELECT snippet actions.

        Args:
            dialect: Dialect of the connection owning the clicked object.

        Returns:
            Labels for SELECT *, SELECT columns and SELECT columns with schema.
        """
        if self._gen_top_n == 0:
            # No limit -> do not show a row-limit keyword
            return "SELECT *", "SELECT", "SELECT (schema)"

        top_n = fmt_int(self._gen_top_n) if self._gen_top_n > TOP_N_DISPLAY_FORMAT_THRESHOLD else str(self._gen_top_n)
        limit = f"{dialect.limit_keyword} {top_n}"
        return f"SELECT * {limit}", f"SELECT {limit}", f"SELECT {limit} (schema)"

    def _dialect_for_item(self, item: QTreeWidgetItem) -> DialectProtocol:
        """Resolve the SQL dialect of the connection owning a tree item.

        Args:
            item: A tree item below a connection node.

        Returns:
            The connection's dialect, or AnsiDialect when no connection is found.
        """
        conn = self._resolve_connection_for_item(item)
        if conn is None:
            return AnsiDialect()
        return self._resolve_dialect(conn)

    def build_drag_text(self, items: Sequence[QTreeWidgetItem]) -> str:
        """Build dialect-aware SQL identifier text for dragged schema items.

        Items are grouped by their owning connection so each group is quoted
        with that connection's dialect. Groups are separated by newlines.

        Args:
            items: The dragged tree items.

        Returns:
            The SQL identifier text, or an empty string when nothing is draggable.
        """
        groups: dict[str | None, list[object]] = {}
        for item in items:
            meta = item.data(0, Qt.ItemDataRole.UserRole)
            groups.setdefault(self._resolve_connection_for_item(item), []).append(meta)

        texts: list[str] = []
        for conn, metas in groups.items():
            dialect: DialectProtocol = AnsiDialect() if conn is None else self._resolve_dialect(conn)
            text = build_identifier_text(metas, dialect)
            if text:
                texts.append(text)

        return "\n".join(texts)

    def _resolve_connection_for_item(self, item: QTreeWidgetItem) -> str | None:
        """Walk up tree to find owning connection."""
        current: QTreeWidgetItem | None = item
        while current is not None:
            meta = current.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(meta, dict) and meta.get("type") == "connection":
                name = meta.get("name")
                return name if isinstance(name, str) else None
            current = current.parent()
        return None

    # ==================================================================
    # Prefetch progress
    # ==================================================================

    def on_schema_progress(self, done: int, total: int) -> None:
        """Handle schema prefetch progress.

        Args:
            done: Number of items done.
            total: Total number of items.

        Returns:
            None
        """
        ui_invoke(self._on_schema_progress_ui, done, total)

    def _on_schema_progress_ui(self, done: int, total: int) -> None:
        """Update UI for schema progress.

        Args:
            done: Number of items done.
            total: Total number of items.
        """
        if total > 1:
            self._logger.debug("SchemaController: schema prefetch progress: %s/%s", done, total)
            self._set_status(
                translate_fmt("SchemaController", self.TR_PRELOADING_SCHEMA_STATUS, done=str(done), total=str(total)),
                1500,
            )
        else:
            self._restore_baseline_status()

    # UI language
    def retranslate_ui(self) -> None:
        """Update translatable UI texts for language changes."""
        for i in range(self._tree.topLevelItemCount()):
            conn_item = self._tree.topLevelItem(i)
            if not conn_item:
                continue

            conn_meta = conn_item.data(0, Qt.ItemDataRole.UserRole)
            if not isinstance(conn_meta, dict) or conn_meta.get("type") != "connection":
                continue

            # Connection name is data, not translated
            conn_name = conn_meta.get("name")
            conn_item.setText(0, conn_name if isinstance(conn_name, str) else "")

            # Database node (if connected)
            if conn_item.childCount() == 0:
                continue

            db_item = conn_item.child(0)
            if db_item is None:
                continue
            db_meta = db_item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(db_meta, dict) and db_meta.get("type") == "database":
                db_name = db_meta.get("name")
                db_item.setText(0, db_name if isinstance(db_name, str) else "")

                # Translate groups and placeholders under database
                for gi in range(db_item.childCount()):
                    group = db_item.child(gi)
                    if not group:
                        continue

                    group_meta = group.data(0, Qt.ItemDataRole.UserRole)
                    if not isinstance(group_meta, dict):
                        continue

                    if group_meta.get("type") == "group":
                        if group_meta.get("group") == "tables":
                            group.setText(0, self._tr(self.TR_TABLES_GROUP))
                        elif group_meta.get("group") == "views":
                            group.setText(0, self._tr(self.TR_VIEWS_GROUP))

                    # Placeholders under tables/views
                    for oi in range(group.childCount()):
                        obj = group.child(oi)
                        if not obj:
                            continue

                        obj_meta = obj.data(0, Qt.ItemDataRole.UserRole)
                        if isinstance(obj_meta, dict) and obj_meta.get("type") == "placeholder":
                            obj.setText(0, self._tr(self.TR_COLUMNS_PLACEHOLDER))
