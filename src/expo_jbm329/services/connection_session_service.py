"""Single owner of database connection session state.

The ``ConnectionSessionService`` is the only component that decides whether a
configured database connection is disconnected, connecting or connected.
Views and controllers read its thread-safe snapshots and subscribe to its
state changes instead of keeping their own authoritative copies.

Several connections can be connected at the same time; every connection has
its own session and generation. A generation is a number that changes on every
connect attempt and teardown, so background work can capture it and later ask
``is_current`` before applying results.

The service is Qt-free. Backend, schema cache and job cancellation operations
are injected as callbacks.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Generator


class ConnectionState(StrEnum):
    """Lifecycle state of one configured database connection."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"


class ConnectionChangeReason(StrEnum):
    """Reason for a connection state change."""

    CONNECT = "connect"
    CONNECT_FAILED = "connect_failed"
    USER_DISCONNECT = "user_disconnect"
    CONFIGURATION_CHANGED = "configuration_changed"
    CONFIGURATION_REMOVED = "configuration_removed"
    SHUTDOWN = "shutdown"


# Configuration changes must not be reported as successful when cleanup failed;
# a connection test would otherwise run against stale backend state.
_PROPAGATING_REASONS = frozenset({
    ConnectionChangeReason.CONFIGURATION_CHANGED,
    ConnectionChangeReason.CONFIGURATION_REMOVED,
})


@dataclass(frozen=True, slots=True)
class ConnectionSession:
    """Immutable snapshot of one connection session.

    Attributes:
        name: Configured connection name.
        state: Current lifecycle state.
        generation: Latest generation assigned to the connection; ``0`` if none.
        last_error: Message from the most recent failed connect, if any.
    """

    name: str
    state: ConnectionState
    generation: int
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class ConnectionStateChange:
    """Event describing a committed connection state change.

    Attributes:
        name: Configured connection name.
        previous: State before the change.
        current: State after the change.
        generation: Generation assigned by the change.
        reason: Why the state changed.
    """

    name: str
    previous: ConnectionState
    current: ConnectionState
    generation: int
    reason: ConnectionChangeReason


type ConnectionStateListener = Callable[[ConnectionStateChange], None]


class ConnectionTransitionError(RuntimeError):
    """Raised when a connection state transition is not allowed."""


def connect_job_scope(name: str) -> str:
    """Return the job-manager scope for connecting one connection.

    Args:
        name: Configured connection name.

    Returns:
        The connect scope.
    """
    return f"db:connect:{name}"


def schema_job_scope(name: str) -> str:
    """Return the job-manager scope for loading one connection's schema.

    Args:
        name: Configured connection name.

    Returns:
        The schema scope.
    """
    return f"db:schema:{name}"


def prefetch_job_scope(name: str) -> str:
    """Return the job-manager scope for prefetching one connection's columns.

    Args:
        name: Configured connection name.

    Returns:
        The column prefetch scope.
    """
    return f"db:prefetch:{name}"


def connection_job_scopes(name: str) -> tuple[str, ...]:
    """Return the job-manager scopes that belong to one connection.

    Args:
        name: Configured connection name.

    Returns:
        Scopes cancelled whenever the connection is torn down.
    """
    return (connect_job_scope(name), schema_job_scope(name), prefetch_job_scope(name))


class ConnectionSessionService:
    """Own the connected/disconnected state of every database connection.

    Queries are thread-safe. Transitions must run on the thread that created
    the service (the UI thread in the application) and must not be started
    from a listener or teardown callback.

    Every teardown (user disconnect, failed connect, configuration change or
    removal, and shutdown) runs the same sequence, and every action runs even
    if an earlier one fails:

    1. Assign a new generation and set the state to disconnected.
    2. Cancel the connection's job scopes.
    3. Clear the connection's schema cache.
    4. Notify listeners.
    5. Close the connection's backend.

    Listeners are notified before the backend is closed so they can still
    read saved connection details while resetting their views.
    """

    __slots__ = (
        "_cancel_scope",
        "_clear_schema",
        "_close_backend",
        "_is_shut_down",
        "_listeners",
        "_lock",
        "_logger",
        "_next_generation",
        "_owner_thread_id",
        "_sessions",
        "_transition_in_progress",
    )

    def __init__(
        self,
        *,
        close_backend: Callable[[str], None],
        clear_schema: Callable[[str], None],
        cancel_scope: Callable[[str], object],
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize the service.

        Args:
            close_backend: Closes the cached database backend for a connection.
            clear_schema: Clears cached schema metadata for a connection.
            cancel_scope: Requests cancellation of background jobs in a scope.
            logger: Optional logger instance.
        """
        self._close_backend = close_backend
        self._clear_schema = clear_schema
        self._cancel_scope = cancel_scope
        self._logger = logger or logging.getLogger("applogger.service")

        self._lock = threading.Lock()
        self._sessions: dict[str, ConnectionSession] = {}
        self._listeners: list[ConnectionStateListener] = []
        # Generations are unique across all connections, so a removed and
        # re-added connection can never make stale work look current.
        self._next_generation = 1
        self._owner_thread_id = threading.get_ident()
        self._transition_in_progress = False
        self._is_shut_down = False

    # ==================================================================
    # Thread-safe queries
    # ==================================================================

    def snapshot(self, name: str) -> ConnectionSession:
        """Return the current session snapshot for a connection.

        Args:
            name: Configured connection name.

        Returns:
            The session snapshot; unknown names are reported as disconnected
            with generation ``0``.
        """
        with self._lock:
            return self._session_locked(name)

    def state(self, name: str) -> ConnectionState:
        """Return the lifecycle state of a connection.

        Args:
            name: Configured connection name.

        Returns:
            The current state.
        """
        return self.snapshot(name).state

    def is_connected(self, name: str) -> bool:
        """Return whether a connection is connected.

        Args:
            name: Configured connection name.

        Returns:
            ``True`` only for the connected state.
        """
        return self.state(name) == ConnectionState.CONNECTED

    def is_open(self, name: str) -> bool:
        """Return whether a connection may use a database backend.

        Args:
            name: Configured connection name.

        Returns:
            ``True`` while the connection is connecting or connected.
        """
        return self.state(name) != ConnectionState.DISCONNECTED

    def generation(self, name: str) -> int:
        """Return the latest generation of a connection.

        Args:
            name: Configured connection name.

        Returns:
            The generation, or ``0`` if the connection has never changed state.
        """
        return self.snapshot(name).generation

    def is_current(self, name: str, generation: int) -> bool:
        """Return whether work started for a generation may still apply results.

        Args:
            name: Configured connection name.
            generation: Generation captured when the work started.

        Returns:
            ``True`` if no connect attempt or teardown happened since then.
        """
        session = self.snapshot(name)
        return session.generation == generation and session.state != ConnectionState.DISCONNECTED

    def connected_names(self) -> list[str]:
        """Return the names of all connected connections.

        Returns:
            Connection names in the order their sessions were first created.
        """
        with self._lock:
            return [name for name, session in self._sessions.items() if session.state == ConnectionState.CONNECTED]

    # ==================================================================
    # Events
    # ==================================================================

    def subscribe(self, listener: ConnectionStateListener) -> Callable[[], None]:
        """Register a listener for committed state changes.

        Args:
            listener: Called with each change, in subscription order.

        Returns:
            A callable that removes the listener; calling it again does nothing.
        """
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe

    # ==================================================================
    # Owner-thread transitions
    # ==================================================================

    def begin_connect(self, name: str) -> int:
        """Start connecting a disconnected connection.

        Args:
            name: Configured connection name.

        Returns:
            The generation that ``complete_connect`` or ``fail_connect`` must pass.

        Raises:
            ValueError: If ``name`` is empty.
            ConnectionTransitionError: If the connection is not disconnected,
                the service is shut down, or the call is re-entrant or made
                from another thread.
        """
        self._require_name(name)
        with self._transition():
            if self._is_shut_down:
                msg = f"Cannot connect {name!r} after shutdown"
                raise ConnectionTransitionError(msg)

            with self._lock:
                previous = self._session_locked(name)
                if previous.state != ConnectionState.DISCONNECTED:
                    msg = f"Cannot connect {name!r} while it is {previous.state}"
                    raise ConnectionTransitionError(msg)
                current = ConnectionSession(name, ConnectionState.CONNECTING, self._take_generation_locked())
                self._sessions[name] = current
                listeners = list(self._listeners)

            change = self._log_change(previous, current, ConnectionChangeReason.CONNECT)
            self._notify(listeners, change, propagate=False)
            return current.generation

    def complete_connect(self, name: str, generation: int) -> bool:
        """Mark a connect attempt as successful.

        Args:
            name: Configured connection name.
            generation: Generation returned by ``begin_connect``.

        Returns:
            ``True`` if the connection became connected; ``False`` if the
            attempt was superseded by a teardown or a newer attempt.

        Raises:
            ConnectionTransitionError: If the call is re-entrant or made from
                another thread.
        """
        with self._transition():
            with self._lock:
                previous = self._session_locked(name)
                if not self._is_pending(previous, generation):
                    self._log_stale(name, generation, previous)
                    return False
                current = replace(previous, state=ConnectionState.CONNECTED, last_error=None)
                self._sessions[name] = current
                listeners = list(self._listeners)

            change = self._log_change(previous, current, ConnectionChangeReason.CONNECT)
            self._notify(listeners, change, propagate=False)
            return True

    def fail_connect(self, name: str, generation: int, error: str) -> bool:
        """Tear down a connect attempt that failed.

        Args:
            name: Configured connection name.
            generation: Generation returned by ``begin_connect``.
            error: User-facing or diagnostic failure message.

        Returns:
            ``True`` if the failure was applied; ``False`` if the attempt was
            superseded by a teardown or a newer attempt.

        Raises:
            ConnectionTransitionError: If the call is re-entrant or made from
                another thread.
        """
        with self._transition():
            with self._lock:
                session = self._session_locked(name)
            if not self._is_pending(session, generation):
                self._log_stale(name, generation, session)
                return False
            self._teardown(name, ConnectionChangeReason.CONNECT_FAILED, last_error=error)
            return True

    def disconnect(self, name: str) -> None:
        """Disconnect a connection at the user's request.

        Teardown failures are logged, not raised. The teardown also runs for a
        disconnected connection, which closes any backend opened implicitly.

        Args:
            name: Configured connection name.

        Raises:
            ValueError: If ``name`` is empty.
            ConnectionTransitionError: If the call is re-entrant or made from
                another thread.
        """
        self._require_name(name)
        with self._transition():
            self._teardown(name, ConnectionChangeReason.USER_DISCONNECT)

    def invalidate(self, name: str) -> None:
        """Tear down a connection after its saved configuration changed.

        Every teardown action runs; the first failure is then raised so callers
        never continue with stale backend state.

        Args:
            name: Configured connection name.

        Raises:
            ValueError: If ``name`` is empty.
            ConnectionTransitionError: If the call is re-entrant or made from
                another thread.
        """
        self._require_name(name)
        with self._transition():
            self._teardown(name, ConnectionChangeReason.CONFIGURATION_CHANGED)

    def remove(self, name: str) -> None:
        """Tear down and forget a connection whose configuration was deleted.

        Every teardown action runs; the first failure is then raised.

        Args:
            name: Configured connection name.

        Raises:
            ValueError: If ``name`` is empty.
            ConnectionTransitionError: If the call is re-entrant or made from
                another thread.
        """
        self._require_name(name)
        with self._transition():
            try:
                self._teardown(name, ConnectionChangeReason.CONFIGURATION_REMOVED)
            finally:
                with self._lock:
                    self._sessions.pop(name, None)

    def shutdown(self) -> None:
        """Tear down every connection that is not disconnected.

        Teardown failures are logged, not raised. Later connect attempts are
        refused.

        Raises:
            ConnectionTransitionError: If the call is re-entrant or made from
                another thread.
        """
        with self._transition():
            self._is_shut_down = True
            with self._lock:
                names = [
                    name for name, session in self._sessions.items() if session.state != ConnectionState.DISCONNECTED
                ]
            for name in names:
                self._teardown(name, ConnectionChangeReason.SHUTDOWN)

    # ==================================================================
    # Internal helpers
    # ==================================================================

    def _teardown(self, name: str, reason: ConnectionChangeReason, *, last_error: str | None = None) -> None:
        with self._lock:
            previous = self._session_locked(name)
            current = ConnectionSession(name, ConnectionState.DISCONNECTED, self._take_generation_locked(), last_error)
            self._sessions[name] = current
            listeners = list(self._listeners)

        change = self._log_change(previous, current, reason)
        propagate = reason in _PROPAGATING_REASONS
        errors: list[Exception] = []

        for scope in connection_job_scopes(name):
            self._run_teardown_action(errors, "cancel_scope", name, partial(self._cancel_scope, scope))
        self._run_teardown_action(errors, "clear_schema", name, partial(self._clear_schema, name))
        errors.extend(self._notify(listeners, change, propagate=propagate))
        self._run_teardown_action(errors, "close_backend", name, partial(self._close_backend, name))

        if propagate and errors:
            raise errors[0]

    def _run_teardown_action(
        self,
        errors: list[Exception],
        action: str,
        name: str,
        callback: Callable[[], object],
    ) -> None:
        try:
            callback()
        # Injected callbacks reach database drivers and job runners that raise
        # arbitrary exception types; every teardown action must still run.
        except Exception as exc:
            self._logger.exception(
                "ConnectionSessionService: teardown action failed (name=%s, action=%s)",
                name,
                action,
            )
            errors.append(exc)

    def _notify(
        self,
        listeners: list[ConnectionStateListener],
        change: ConnectionStateChange,
        *,
        propagate: bool,
    ) -> list[Exception]:
        errors: list[Exception] = []
        for listener in listeners:
            try:
                listener(change)
            # Listeners belong to independent views; one failing view must not
            # prevent the others from following the state change.
            except Exception as exc:
                self._logger.exception(
                    "ConnectionSessionService: listener failed (name=%s, reason=%s)",
                    change.name,
                    change.reason,
                )
                if propagate:
                    errors.append(exc)
        return errors

    @contextmanager
    def _transition(self) -> Generator[None]:
        if threading.get_ident() != self._owner_thread_id:
            msg = "Connection state transitions must run on the thread that created the service"
            raise ConnectionTransitionError(msg)
        if self._transition_in_progress:
            msg = "Connection state transitions must not start while another transition is running"
            raise ConnectionTransitionError(msg)
        self._transition_in_progress = True
        try:
            yield
        finally:
            self._transition_in_progress = False

    def _session_locked(self, name: str) -> ConnectionSession:
        session = self._sessions.get(name)
        if session is None:
            return ConnectionSession(name, ConnectionState.DISCONNECTED, 0)
        return session

    def _take_generation_locked(self) -> int:
        generation = self._next_generation
        self._next_generation += 1
        return generation

    @staticmethod
    def _is_pending(session: ConnectionSession, generation: int) -> bool:
        return session.state == ConnectionState.CONNECTING and session.generation == generation

    @staticmethod
    def _require_name(name: str) -> None:
        if not name:
            msg = "Connection name must not be empty"
            raise ValueError(msg)

    def _log_change(
        self,
        previous: ConnectionSession,
        current: ConnectionSession,
        reason: ConnectionChangeReason,
    ) -> ConnectionStateChange:
        self._logger.info(
            "ConnectionSessionService: state changed (name=%s, previous=%s, current=%s, generation=%d, reason=%s)",
            current.name,
            previous.state,
            current.state,
            current.generation,
            reason,
        )
        return ConnectionStateChange(current.name, previous.state, current.state, current.generation, reason)

    def _log_stale(self, name: str, generation: int, session: ConnectionSession) -> None:
        self._logger.debug(
            "ConnectionSessionService: ignoring stale connect result (name=%s, generation=%d, current=%d, state=%s)",
            name,
            generation,
            session.generation,
            session.state,
        )
