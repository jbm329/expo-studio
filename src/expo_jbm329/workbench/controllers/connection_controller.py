"""Connection controller for managing database connections in the Expo application.

This module provides the ConnectionController class, which handles connection
selection, schema loading, and related UI state management. It includes several
Protocol definitions for type-safe callback definitions.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from expo_jbm329.services.connection_session_service import ConnectionState

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from expo_jbm329.services.connection_session_service import ConnectionSessionService, ConnectionStateChange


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
        self._load_schema: Callable[[str, bool], None] | None = None
        self._on_connection_list_changed: list[Callable[[], None]] = []
        self._on_connection_connected: list[Callable[[str], None]] = []

    # ==================================================================
    # Public connection API
    # ==================================================================

    def connect(self, name: str) -> None:
        """Connect a database connection, or re-sync one that is already connected.

        Connecting never disconnects other connections. For a connected
        connection the schema is loaded again and connected callbacks run
        again, so views that drifted from the connection state are restored.
        A request for a connection that is still connecting is ignored. If the
        schema fails to load, the connection ends up disconnected and the
        error is re-raised for the caller to report.

        Args:
            name: Configured connection name.

        Raises:
            RuntimeError: If the schema loader is not bound.
            Exception: The schema loader's failure, after the teardown.
        """
        if not name:
            return
        if self._load_schema is None:
            msg = "ConnectionController not wired: load_schema is missing"
            raise RuntimeError(msg)

        state = self._sessions.state(name)
        if state == ConnectionState.CONNECTING:
            self._logger.debug("ConnectionController: connect ignored, already connecting (%s)", name)
            return

        if state == ConnectionState.CONNECTED:
            self._logger.info("ConnectionController: re-syncing connected connection %s", name)
            try:
                self._load_schema(name, False)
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
                self._logger.debug("ConnectionController: re-sync failed, disconnecting (%s)", name)
                self._sessions.disconnect(name)
                raise
            self._notify_connected(name)
            return

        self._logger.info("ConnectionController: connecting to %s", name)
        generation = self._sessions.begin_connect(name)

        try:
            self._load_schema(name, False)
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
            self._logger.debug("ConnectionController: connection failed (%s)", name)
            # Ignored by the owner when a disconnect already ended this attempt.
            self._sessions.fail_connect(name, generation, str(exc))
            raise

        if self._sessions.complete_connect(name, generation):
            self._notify_connected(name)

    def disconnect(self, name: str) -> None:
        """Disconnect a database connection.

        Teardown failures are logged by the session owner, not raised. Other
        connections stay connected.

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

    def bind_schema_loader(self, loader: Callable[[str, bool], None]) -> None:
        """Bind schema loading callback."""
        self._load_schema = loader

    # ==================================================================
    # Internal helpers
    # ==================================================================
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
