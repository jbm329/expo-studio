"""Tests for the connection session owner service."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field

import pytest

from expo_jbm329.services.connection_session_service import (
    ConnectionChangeReason,
    ConnectionSession,
    ConnectionSessionService,
    ConnectionState,
    ConnectionStateChange,
    ConnectionTransitionError,
    connection_job_scopes,
)


@dataclass
class Recorder:
    """Records injected teardown callbacks and listener calls in order."""

    calls: list[tuple[str, str]] = field(default_factory=list)
    changes: list[ConnectionStateChange] = field(default_factory=list)
    failing: set[str] = field(default_factory=set)

    def _record(self, action: str, value: str) -> None:
        self.calls.append((action, value))
        if action in self.failing:
            msg = f"{action} failed"
            raise RuntimeError(msg)

    def close_backend(self, name: str) -> None:
        self._record("close_backend", name)

    def clear_schema(self, name: str) -> None:
        self._record("clear_schema", name)

    def cancel_scope(self, scope: str) -> int:
        self._record("cancel_scope", scope)
        return 0

    def listener(self, change: ConnectionStateChange) -> None:
        self.changes.append(change)
        self._record("listener", change.name)


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def service(recorder: Recorder) -> ConnectionSessionService:
    owner = ConnectionSessionService(
        close_backend=recorder.close_backend,
        clear_schema=recorder.clear_schema,
        cancel_scope=recorder.cancel_scope,
    )
    owner.subscribe(recorder.listener)
    return owner


def connect(service: ConnectionSessionService, name: str) -> int:
    generation = service.begin_connect(name)
    assert service.complete_connect(name, generation)
    return generation


def teardown_calls(name: str) -> list[tuple[str, str]]:
    return [
        *(("cancel_scope", scope) for scope in connection_job_scopes(name)),
        ("clear_schema", name),
        ("listener", name),
        ("close_backend", name),
    ]


def test_unknown_connection_is_disconnected(service: ConnectionSessionService) -> None:
    assert service.snapshot("Sales") == ConnectionSession("Sales", ConnectionState.DISCONNECTED, 0)
    assert not service.is_connected("Sales")
    assert service.generation("Sales") == 0
    assert service.connected_names() == []


def test_connect_moves_through_connecting_to_connected(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    generation = service.begin_connect("Sales")

    assert service.state("Sales") == ConnectionState.CONNECTING
    assert service.is_current("Sales", generation)
    assert service.complete_connect("Sales", generation)
    assert service.is_connected("Sales")
    assert service.generation("Sales") == generation
    assert [(c.previous, c.current, c.reason) for c in recorder.changes] == [
        (ConnectionState.DISCONNECTED, ConnectionState.CONNECTING, ConnectionChangeReason.CONNECT),
        (ConnectionState.CONNECTING, ConnectionState.CONNECTED, ConnectionChangeReason.CONNECT),
    ]
    assert all(change.generation == generation for change in recorder.changes)


def test_connection_is_open_while_connecting_or_connected(service: ConnectionSessionService) -> None:
    assert not service.is_open("Sales")

    generation = service.begin_connect("Sales")
    assert service.is_open("Sales")
    assert not service.is_connected("Sales")

    service.complete_connect("Sales", generation)
    assert service.is_open("Sales")

    service.disconnect("Sales")
    assert not service.is_open("Sales")


def test_several_connections_stay_connected_independently(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    sales_generation = connect(service, "Sales")
    connect(service, "Finance")
    recorder.calls.clear()

    service.disconnect("Finance")

    assert service.connected_names() == ["Sales"]
    assert service.is_current("Sales", sales_generation)
    assert all("Sales" not in value for _, value in recorder.calls)


@pytest.mark.parametrize("state", ["connecting", "connected"])
def test_begin_connect_refuses_a_connection_that_is_not_disconnected(
    service: ConnectionSessionService,
    state: str,
) -> None:
    generation = service.begin_connect("Sales")
    if state == "connected":
        service.complete_connect("Sales", generation)

    with pytest.raises(ConnectionTransitionError, match="Sales"):
        service.begin_connect("Sales")

    assert service.generation("Sales") == generation


@pytest.mark.parametrize("method", ["begin_connect", "disconnect", "invalidate", "remove"])
def test_empty_connection_name_is_rejected(service: ConnectionSessionService, method: str) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        getattr(service, method)("")


def test_disconnect_runs_teardown_in_order(service: ConnectionSessionService, recorder: Recorder) -> None:
    generation = connect(service, "Sales")
    recorder.calls.clear()
    recorder.changes.clear()

    service.disconnect("Sales")

    assert recorder.calls == teardown_calls("Sales")
    (change,) = recorder.changes
    assert change.previous == ConnectionState.CONNECTED
    assert change.current == ConnectionState.DISCONNECTED
    assert change.reason == ConnectionChangeReason.USER_DISCONNECT
    assert change.generation > generation
    assert not service.is_current("Sales", generation)


def test_disconnect_of_disconnected_connection_still_tears_down(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    service.disconnect("Sales")

    assert recorder.calls == teardown_calls("Sales")
    (change,) = recorder.changes
    assert change.previous == change.current == ConnectionState.DISCONNECTED


@pytest.mark.parametrize("failing", ["cancel_scope", "clear_schema", "listener", "close_backend"])
def test_disconnect_runs_every_action_and_logs_failures(
    service: ConnectionSessionService,
    recorder: Recorder,
    caplog: pytest.LogCaptureFixture,
    failing: str,
) -> None:
    connect(service, "Sales")
    recorder.calls.clear()
    recorder.failing.add(failing)

    with caplog.at_level(logging.ERROR, logger="applogger.service"):
        service.disconnect("Sales")

    assert recorder.calls == teardown_calls("Sales")
    assert not service.is_connected("Sales")
    assert "ConnectionSessionService" in caplog.text


@pytest.mark.parametrize("failing", ["clear_schema", "listener", "close_backend"])
def test_invalidate_runs_every_action_then_raises_first_failure(
    service: ConnectionSessionService,
    recorder: Recorder,
    failing: str,
) -> None:
    connect(service, "Sales")
    recorder.calls.clear()
    recorder.failing.add(failing)

    with pytest.raises(RuntimeError, match=f"{failing} failed"):
        service.invalidate("Sales")

    assert recorder.calls == teardown_calls("Sales")
    assert recorder.changes[-1].reason == ConnectionChangeReason.CONFIGURATION_CHANGED
    assert not service.is_connected("Sales")
    # The guard is released after a failed transition.
    service.disconnect("Sales")


def test_failing_listener_does_not_stop_other_listeners(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    def failing_listener(change: ConnectionStateChange) -> None:
        msg = f"view failed for {change.name}"
        raise RuntimeError(msg)

    service.subscribe(failing_listener)
    later: list[ConnectionStateChange] = []
    service.subscribe(later.append)

    connect(service, "Sales")
    service.disconnect("Sales")

    assert len(later) == len(recorder.changes) == 3


def test_fail_connect_tears_down_and_keeps_the_error(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    generation = service.begin_connect("Sales")
    recorder.calls.clear()

    assert service.fail_connect("Sales", generation, "Login failed")

    assert recorder.calls == teardown_calls("Sales")
    assert recorder.changes[-1].reason == ConnectionChangeReason.CONNECT_FAILED
    snapshot = service.snapshot("Sales")
    assert snapshot.state == ConnectionState.DISCONNECTED
    assert snapshot.last_error == "Login failed"

    connect(service, "Sales")
    assert service.snapshot("Sales").last_error is None


def test_fail_connect_logs_teardown_failures_without_raising(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    generation = service.begin_connect("Sales")
    recorder.failing.add("close_backend")

    assert service.fail_connect("Sales", generation, "Login failed")
    assert service.state("Sales") == ConnectionState.DISCONNECTED


def test_results_of_a_superseded_connect_are_ignored(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    stale_generation = service.begin_connect("Sales")
    service.disconnect("Sales")
    current_generation = service.begin_connect("Sales")
    recorder.calls.clear()
    recorder.changes.clear()

    assert not service.is_current("Sales", stale_generation)
    assert not service.complete_connect("Sales", stale_generation)
    assert not service.fail_connect("Sales", stale_generation, "Late failure")

    assert recorder.calls == []
    assert recorder.changes == []
    assert service.state("Sales") == ConnectionState.CONNECTING
    assert service.is_current("Sales", current_generation)


def test_remove_forgets_the_connection_without_reusing_generations(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    old_generation = connect(service, "Sales")
    recorder.calls.clear()

    service.remove("Sales")

    assert recorder.calls == teardown_calls("Sales")
    assert recorder.changes[-1].reason == ConnectionChangeReason.CONFIGURATION_REMOVED
    assert service.snapshot("Sales") == ConnectionSession("Sales", ConnectionState.DISCONNECTED, 0)
    assert service.begin_connect("Sales") > old_generation
    assert not service.is_current("Sales", old_generation)


def test_shutdown_tears_down_open_sessions_and_refuses_new_connects(
    service: ConnectionSessionService,
    recorder: Recorder,
) -> None:
    connect(service, "Sales")
    service.begin_connect("Finance")
    service.disconnect("Archive")
    recorder.calls.clear()
    recorder.changes.clear()
    recorder.failing.add("close_backend")

    service.shutdown()

    assert recorder.calls == teardown_calls("Sales") + teardown_calls("Finance")
    assert {change.reason for change in recorder.changes} == {ConnectionChangeReason.SHUTDOWN}
    assert service.connected_names() == []
    with pytest.raises(ConnectionTransitionError, match="after shutdown"):
        service.begin_connect("Sales")


def test_transition_from_listener_is_rejected(service: ConnectionSessionService) -> None:
    rejected: list[ConnectionTransitionError] = []

    def reentrant_listener(change: ConnectionStateChange) -> None:
        if change.current != ConnectionState.CONNECTED:
            return
        with pytest.raises(ConnectionTransitionError, match="another transition") as error:
            service.disconnect(change.name)
        rejected.append(error.value)

    service.subscribe(reentrant_listener)

    connect(service, "Sales")

    assert len(rejected) == 1
    assert service.is_connected("Sales")


def test_transition_from_teardown_callback_is_rejected(recorder: Recorder) -> None:
    rejected: list[ConnectionTransitionError] = []
    owner: ConnectionSessionService

    def close_backend(name: str) -> None:
        try:
            owner.disconnect(name)
        except ConnectionTransitionError as exc:
            rejected.append(exc)

    owner = ConnectionSessionService(
        close_backend=close_backend,
        clear_schema=recorder.clear_schema,
        cancel_scope=recorder.cancel_scope,
    )

    owner.disconnect("Sales")

    assert len(rejected) == 1


def test_transitions_from_another_thread_are_rejected_but_reads_work(
    service: ConnectionSessionService,
) -> None:
    generation = connect(service, "Sales")
    results: dict[str, object] = {}

    def worker() -> None:
        results["is_current"] = service.is_current("Sales", generation)
        results["connected"] = service.connected_names()
        try:
            service.disconnect("Sales")
        except ConnectionTransitionError as exc:
            results["error"] = exc

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert results["is_current"] is True
    assert results["connected"] == ["Sales"]
    assert isinstance(results["error"], ConnectionTransitionError)
    assert service.is_connected("Sales")


def test_unsubscribe_stops_notifications_and_is_repeatable(
    service: ConnectionSessionService,
) -> None:
    received: list[ConnectionStateChange] = []
    unsubscribe = service.subscribe(received.append)

    unsubscribe()
    unsubscribe()
    connect(service, "Sales")

    assert received == []


def test_state_changes_are_logged(service: ConnectionSessionService, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="applogger.service"):
        generation = connect(service, "Sales")

    assert (
        "state changed (name=Sales, previous=connecting, current=connected, "
        f"generation={generation}, reason=connect)" in caplog.text
    )


def test_connection_job_scopes_are_namespaced_per_connection() -> None:
    assert connection_job_scopes("Sales") == ("db:connect:Sales", "db:schema:Sales", "db:prefetch:Sales")
