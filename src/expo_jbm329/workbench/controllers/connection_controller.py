"""Connection controller for managing database connections in the Expo application.

This module provides the ConnectionController class, which handles connection
selection, schema loading, and related UI state management. It includes several
Protocol definitions for type-safe callback definitions.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from expo_jbm329.services.connection_session_service import (
    ConnectionState,
    connect_job_scope,
    schema_job_scope,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from expo_jbm329.services.connection_session_service import ConnectionSessionService, ConnectionStateChange

FailureCallback = Callable[[Exception], None]


@dataclass(frozen=True, slots=True)
class SchemaLoadRequest:
    """One background schema load started by a connect, re-sync or refresh.

    The loader reports exactly one outcome through ``on_loaded`` or
    ``on_failed`` unless ``is_current`` turns false first; results of stale
    loads must be discarded without calling either.

    Attributes:
        connection_name: Configured connection name.
        force_refresh: Whether cached schema must be discarded first.
        scope: Job scope the background work runs in; the connection owner
            cancels it on every teardown.
        is_current: Returns whether results may still be applied.
        on_loaded: Called on the UI thread after the schema was shown.
        on_failed: Called on the UI thread with the failure.
    """

    connection_name: str
    force_refresh: bool
    scope: str
    is_current: Callable[[], bool]
    on_loaded: Callable[[], None]
    on_failed: FailureCallback


class ConnectionController:
    """Controller for managing database connections in the Expo application.

    This class handles connection selection, schema loading, and UI state
    management. It maintains the connection dropdown widget in the toolbar,
    responds to selection changes, and coordinates with other services to
    load schemas and update UI state.

    Connection state is owned by the injected ``ConnectionSessionService``.
    Several connections can be connected at the same time; there is no
    active connection.

    All dependencies are injected as callbacks, ensuring the controller
    remains decoupled from ExpoStudio implementation details.
    """

    __slots__ = (
        "__weakref__",
        "_get_connection_names",
        "_load_schema",
        "_logger",
        "_on_connection_connected",
        "_on_connection_list_changed",
        "_sessions",
    )
    """
    Note:
    This controller uses explicit two-phase wiring.

    Certain callbacks (schema loading, schema clearing) are bound
    after both ConnectionController and SchemaController are created.
    This is intentional and required to avoid circular construction
    dependencies in the Qt workbench.
    """

    def __init__(
        self,
        *,
        get_connection_names: Callable[[], Iterable[str]],
        sessions: ConnectionSessionService,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize the ConnectionController.

        Args:
            get_connection_names: Callback to retrieve available connection names.
            sessions: Owner of connection state and teardown.
            logger: Optional logger instance.
        """
        self._get_connection_names = get_connection_names
        self._sessions = sessions
        self._logger = logger or logging.getLogger("applogger.ui")

        # Wired later (explicitly)
        self._load_schema: Callable[[SchemaLoadRequest], None] | None = None
        self._on_connection_list_changed: list[Callable[[], None]] = []
        self._on_connection_connected: list[Callable[[str], None]] = []

    # ==================================================================
    # Public connection API
    # ==================================================================

    def connect(self, name: str, on_failed: FailureCallback | None = None) -> None:
        """Connect a database connection, or re-sync one that is already connected.

        The schema loads in the background, so this returns before the
        connection is connected. Connecting never disconnects other
        connections. For a connected connection the schema is loaded again and
        connected callbacks run again, so views that drifted from the
        connection state are restored. A request for a connection that is
        still connecting is ignored. If the schema fails to load, the
        connection is torn down before ``on_failed`` runs. Attempts superseded
        by a disconnect or a newer attempt end silently.

        Args:
            name: Configured connection name.
            on_failed: Called on the UI thread with the failure, after the teardown.

        Raises:
            RuntimeError: If the schema loader is not bound, or the connection
                owner refuses the connect, such as after shutdown.
        """
        if not name:
            return
        loader = self._require_loader()

        state = self._sessions.state(name)
        if state == ConnectionState.CONNECTING:
            self._logger.debug("ConnectionController: connect ignored, already connecting (%s)", name)
            return

        if state == ConnectionState.CONNECTED:
            self._logger.info("ConnectionController: re-syncing connected connection %s", name)
            self._reload_connected(
                name, loader, force_refresh=False, scope=connect_job_scope(name), on_failed=on_failed
            )
            return

        self._logger.info("ConnectionController: connecting to %s", name)
        generation = self._sessions.begin_connect(name)

        def loaded() -> None:
            if self._sessions.complete_connect(name, generation):
                self._notify_connected(name)

        def failed(error: Exception) -> None:
            # Ignored by the owner when a disconnect already ended this attempt.
            if not self._sessions.fail_connect(name, generation, str(error)):
                return
            self._logger.debug("ConnectionController: connection failed (%s)", name)
            if on_failed is not None:
                on_failed(error)

        loader(
            SchemaLoadRequest(
                connection_name=name,
                force_refresh=False,
                scope=connect_job_scope(name),
                is_current=lambda: self._sessions.is_current(name, generation),
                on_loaded=loaded,
                on_failed=failed,
            )
        )

    def refresh(self, name: str, on_failed: FailureCallback | None = None) -> None:
        """Reload the schema of a connected connection in the background.

        Unlike a re-sync, connected callbacks do not run again. A failed
        reload disconnects the connection before ``on_failed`` runs, because
        its schema browser and autocomplete can no longer be trusted. A
        connection that is not connected is left alone.

        Args:
            name: Configured connection name.
            on_failed: Called on the UI thread with the failure, after the teardown.

        Raises:
            RuntimeError: If the schema loader is not bound.
        """
        if not name:
            return
        loader = self._require_loader()

        if self._sessions.state(name) != ConnectionState.CONNECTED:
            self._logger.debug("ConnectionController: refresh ignored, not connected (%s)", name)
            return

        self._logger.info("ConnectionController: refreshing schema of %s", name)
        self._reload_connected(name, loader, force_refresh=True, scope=schema_job_scope(name), on_failed=on_failed)

    def disconnect(self, name: str) -> None:
        """Disconnect a database connection, or cancel an attempt that is still connecting.

        Teardown failures are logged by the session owner, not raised. Other
        connections stay connected. A cancelled attempt's schema load is
        discarded when it finishes.

        Args:
            name: Configured connection name.
        """
        if not name:
            return

        self._logger.info("ConnectionController: disconnecting from %s", name)
        self._sessions.disconnect(name)

    def shutdown(self) -> None:
        """Tear down every open connection before the application closes."""
        self._logger.info("ConnectionController: shutting down connections")
        self._sessions.shutdown()

    def get_connection_names(self) -> list[str]:
        """Return available connection names."""
        return list(self._get_connection_names())

    def invalidate_configuration(self, name: str) -> None:
        """Tear down a connection after its saved configuration changed or was deleted.

        Unlike a best-effort user disconnect, failures propagate to the caller
        so a connection test cannot report success using stale configuration.
        A connection that is no longer configured is removed from the owner.

        Args:
            name: Configured connection name.
        """
        if name in self.get_connection_names():
            self._sessions.invalidate(name)
        else:
            self._sessions.remove(name)

    def on_connection_connected(self, callback: Callable[[str], None]) -> None:
        """Register a callback invoked after a connection connected or re-synced.

        Args:
            callback: Called with the connection name.
        """
        self._on_connection_connected.append(callback)

    def on_connection_invalidated(self, callback: Callable[[str], None]) -> None:
        """Subscribe to every teardown of a connection.

        The callback runs for disconnects, failed connects, configuration
        changes, removals and shutdown, before the connection's backend closes.

        Args:
            callback: Called with the connection name.
        """

        def on_session_changed(change: ConnectionStateChange) -> None:
            if change.current == ConnectionState.DISCONNECTED:
                callback(change.name)

        self._sessions.subscribe(on_session_changed)

    def on_connection_state_changed(self, callback: Callable[[str], None]) -> None:
        """Subscribe to every state change of a connection.

        The callback runs when a connection starts connecting, connects or is
        torn down, after the owner committed the new state.

        Args:
            callback: Called with the connection name.
        """

        def on_session_changed(change: ConnectionStateChange) -> None:
            callback(change.name)

        self._sessions.subscribe(on_session_changed)

    def on_connection_list_changed(self, callback: Callable[[], None]) -> None:
        """Register a callback to be invoked when connection state changes."""
        self._on_connection_list_changed.append(callback)

    def bind_schema_loader(self, loader: Callable[[SchemaLoadRequest], None]) -> None:
        """Bind the loader that loads and shows a connection's schema in the background.

        Args:
            loader: Starts the load described by the request and returns at once.
        """
        self._load_schema = loader

    # ==================================================================
    # Internal helpers
    # ==================================================================
    def _require_loader(self) -> Callable[[SchemaLoadRequest], None]:
        if self._load_schema is None:
            msg = "ConnectionController not wired: load_schema is missing"
            raise RuntimeError(msg)
        return self._load_schema

    def _reload_connected(
        self,
        name: str,
        loader: Callable[[SchemaLoadRequest], None],
        *,
        force_refresh: bool,
        scope: str,
        on_failed: FailureCallback | None,
    ) -> None:
        """Load the schema of a connected connection again without a new session.

        A re-sync (``force_refresh=False``) runs connected callbacks after the
        load; a refresh does not. A failure disconnects the connection.
        """
        generation = self._sessions.generation(name)

        def is_current() -> bool:
            return self._sessions.is_current(name, generation)

        def loaded() -> None:
            if not force_refresh and is_current():
                self._notify_connected(name)

        def failed(error: Exception) -> None:
            if not is_current():
                return
            self._logger.debug("ConnectionController: schema reload failed, disconnecting (%s)", name)
            self._sessions.disconnect(name)
            if on_failed is not None:
                on_failed(error)

        loader(
            SchemaLoadRequest(
                connection_name=name,
                force_refresh=force_refresh,
                scope=scope,
                is_current=is_current,
                on_loaded=loaded,
                on_failed=failed,
            )
        )

    def _notify_connected(self, name: str) -> None:
        for callback in self._on_connection_connected:
            try:
                callback(name)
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
                self._logger.exception("ConnectionController: connected callback failed")

    def _emit(self, callbacks: list[Callable[[], None]]) -> None:
        for cb in callbacks:
            try:
                cb()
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
                self._logger.exception("ConnectionController callback failed")
