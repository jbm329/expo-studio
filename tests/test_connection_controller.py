from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from expo_jbm329.services.connection_session_service import (
    ConnectionChangeReason,
    ConnectionSessionService,
    ConnectionState,
    ConnectionStateChange,
)
from expo_jbm329.workbench.controllers.connection_controller import ConnectionController, SchemaLoadRequest


class RecordingLoader:
    """Schema loader that records requests and, unless deferred, completes them at once."""

    def __init__(self) -> None:
        self.requests: list[SchemaLoadRequest] = []
        self.error: Exception | None = None
        self.defer = False

    def __call__(self, request: SchemaLoadRequest) -> None:
        self.requests.append(request)
        if not self.defer:
            self.finish(request)

    def finish(self, request: SchemaLoadRequest, error: Exception | None = None) -> None:
        # A real loader discards results of stale requests without calling back.
        if not request.is_current():
            return
        failure = error if error is not None else self.error
        if failure is None:
            request.on_loaded()
        else:
            request.on_failed(failure)

    def calls(self) -> list[tuple[str, bool, str]]:
        return [(request.connection_name, request.force_refresh, request.scope) for request in self.requests]


@pytest.fixture
def controller():
    get_connection_names = MagicMock(return_value=["Conn1", "Conn2"])
    clear_schema_cache = MagicMock()
    close_db_connection = MagicMock()
    sessions = ConnectionSessionService(
        close_backend=close_db_connection,
        clear_schema=clear_schema_cache,
        cancel_scope=MagicMock(return_value=0),
    )
    ctrl = ConnectionController(
        get_connection_names=get_connection_names,
        sessions=sessions,
    )
    load_schema = RecordingLoader()
    ctrl.bind_schema_loader(load_schema)
    return ctrl, {
        "get_names": get_connection_names,
        "load": load_schema,
        "clear_cache": clear_schema_cache,
        "close": close_db_connection,
        "sessions": sessions,
    }


def test_initial_state(controller):
    ctrl, mocks = controller

    assert mocks["sessions"].connected_names() == []
    assert ctrl.get_connection_names() == ["Conn1", "Conn2"]
    mocks["get_names"].assert_called_once_with()


def test_connect_loads_schema_and_notifies_connected(controller):
    ctrl, mocks = controller
    callback = MagicMock()
    ctrl.on_connection_connected(callback)

    ctrl.connect("Conn1")

    assert mocks["sessions"].is_connected("Conn1")
    assert mocks["load"].calls() == [("Conn1", False, "db:connect:Conn1")]
    callback.assert_called_once_with("Conn1")


def test_connect_returns_while_the_schema_loads_in_the_background(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    loader = mocks["load"]
    loader.defer = True
    callback = MagicMock()
    ctrl.on_connection_connected(callback)

    ctrl.connect("Conn1")

    assert sessions.state("Conn1") == ConnectionState.CONNECTING
    callback.assert_not_called()

    loader.finish(loader.requests[-1])

    assert sessions.is_connected("Conn1")
    callback.assert_called_once_with("Conn1")


def test_connect_to_connected_connection_resyncs_without_new_session(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    callback = MagicMock()
    ctrl.connect("Conn1")
    generation = sessions.generation("Conn1")
    ctrl.on_connection_connected(callback)
    mocks["load"].requests.clear()

    ctrl.connect("Conn1")

    assert mocks["load"].calls() == [("Conn1", False, "db:connect:Conn1")]
    callback.assert_called_once_with("Conn1")
    assert sessions.is_current("Conn1", generation)


def test_connect_while_connecting_is_ignored(controller):
    ctrl, mocks = controller
    loader = mocks["load"]
    loader.defer = True
    callback = MagicMock()
    ctrl.on_connection_connected(callback)
    ctrl.connect("Conn1")

    ctrl.connect("Conn1")
    loader.finish(loader.requests[0])

    assert len(loader.requests) == 1
    assert mocks["sessions"].is_connected("Conn1")
    callback.assert_called_once_with("Conn1")


def test_disconnect_connection(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")

    ctrl.disconnect("Conn1")

    assert not mocks["sessions"].is_connected("Conn1")
    mocks["clear_cache"].assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")


def test_disconnect_keeps_other_connections_connected(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    ctrl.connect("Conn2")

    ctrl.disconnect("Conn2")

    assert mocks["sessions"].connected_names() == ["Conn1"]
    mocks["clear_cache"].assert_called_once_with("Conn2")
    mocks["close"].assert_called_once_with("Conn2")


def test_disconnect_without_name_does_nothing(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")

    ctrl.disconnect("")

    assert mocks["sessions"].is_connected("Conn1")
    mocks["close"].assert_not_called()


def test_connect_without_schema_loader_raises():
    ctrl = ConnectionController(
        get_connection_names=list,
        sessions=ConnectionSessionService(
            close_backend=lambda _: None,
            clear_schema=lambda _: None,
            cancel_scope=lambda _: 0,
        ),
    )

    with pytest.raises(RuntimeError, match="load_schema is missing"):
        ctrl.connect("Conn1")


@pytest.mark.parametrize("connected", [True, False])
def test_invalidate_configuration_closes_backend_and_clears_schema(controller, connected):
    ctrl, mocks = controller
    ctrl.connect("Conn1" if connected else "Conn2")
    ctrl.invalidate_configuration("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    mocks["clear_cache"].assert_called_once_with("Conn1")
    assert mocks["sessions"].connected_names() == ([] if connected else ["Conn2"])


def test_invalidate_configuration_propagates_disposal_failure(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    mocks["close"].side_effect = RuntimeError("disposal failed")
    with pytest.raises(RuntimeError, match="disposal failed"):
        ctrl.invalidate_configuration("Conn1")
    assert not mocks["sessions"].is_connected("Conn1")


def test_invalidate_configuration_removes_deleted_connection(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn1")
    changes = record_changes(sessions)
    mocks["get_names"].return_value = ["Conn2"]

    ctrl.invalidate_configuration("Conn1")

    assert [(change.name, change.reason) for change in changes] == [
        ("Conn1", ConnectionChangeReason.CONFIGURATION_REMOVED),
    ]
    assert sessions.snapshot("Conn1").generation == 0
    mocks["close"].assert_called_once_with("Conn1")


def test_shutdown_tears_down_every_connection_and_refuses_connects(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn1")
    ctrl.connect("Conn2")
    changes = record_changes(sessions)

    ctrl.shutdown()

    assert sessions.connected_names() == []
    assert {(change.name, change.reason) for change in changes} == {
        ("Conn1", ConnectionChangeReason.SHUTDOWN),
        ("Conn2", ConnectionChangeReason.SHUTDOWN),
    }
    assert sorted(call.args[0] for call in mocks["close"].call_args_list) == ["Conn1", "Conn2"]
    with pytest.raises(RuntimeError):
        ctrl.connect("Conn1")


@pytest.mark.parametrize("operation", ["disconnect", "invalidate_configuration"])
@pytest.mark.parametrize("connected", [True, False])
def test_invalidation_notifies_before_backend_close_for_every_connection(controller, operation, connected):
    ctrl, mocks = controller
    ctrl.connect("Conn1" if connected else "Conn2")
    seen = []
    ctrl.on_connection_invalidated(lambda name: seen.append((name, mocks["close"].call_count)))
    getattr(ctrl, operation)("Conn1")
    assert seen == [("Conn1", 0)]


def test_connecting_another_connection_does_not_invalidate_properties(controller):
    ctrl, _ = controller
    callback = MagicMock()
    ctrl.on_connection_invalidated(callback)
    ctrl.connect("Conn1")
    ctrl.connect("Conn2")
    callback.assert_not_called()
    ctrl.disconnect("Conn1")
    ctrl.connect("Conn1")
    callback.assert_called_once_with("Conn1")


def record_changes(sessions: ConnectionSessionService) -> list[ConnectionStateChange]:
    changes: list[ConnectionStateChange] = []
    sessions.subscribe(changes.append)
    return changes


def test_connect_delegates_connection_state_to_the_owner(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    changes = record_changes(sessions)

    ctrl.connect("Conn1")
    ctrl.connect("Conn2")

    assert sessions.connected_names() == ["Conn1", "Conn2"]
    assert [(change.name, change.current) for change in changes] == [
        ("Conn1", ConnectionState.CONNECTING),
        ("Conn1", ConnectionState.CONNECTED),
        ("Conn2", ConnectionState.CONNECTING),
        ("Conn2", ConnectionState.CONNECTED),
    ]


def test_connecting_a_connected_connection_keeps_its_session(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn1")
    generation = sessions.generation("Conn1")
    ctrl.connect("Conn2")
    mocks["load"].requests.clear()

    ctrl.connect("Conn1")

    assert mocks["load"].calls() == [("Conn1", False, "db:connect:Conn1")]
    assert sessions.is_current("Conn1", generation)
    assert sessions.connected_names() == ["Conn1", "Conn2"]


@pytest.mark.parametrize(
    ("operation", "reason"),
    [
        ("disconnect", ConnectionChangeReason.USER_DISCONNECT),
        ("invalidate_configuration", ConnectionChangeReason.CONFIGURATION_CHANGED),
    ],
)
def test_teardown_delegates_to_the_owner(controller, operation, reason):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn1")
    changes = record_changes(sessions)

    getattr(ctrl, operation)("Conn1")

    assert not sessions.is_connected("Conn1")
    assert [(change.name, change.current, change.reason) for change in changes] == [
        ("Conn1", ConnectionState.DISCONNECTED, reason),
    ]


def test_failed_connect_tears_down_the_owner_session_before_reporting(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn2")
    invalidated = MagicMock()
    ctrl.on_connection_invalidated(invalidated)
    error = ConnectionError("Login failed")
    mocks["load"].error = error
    reported = []

    ctrl.connect("Conn1", lambda exc: reported.append((exc, sessions.state("Conn1"))))

    assert reported == [(error, ConnectionState.DISCONNECTED)]
    assert sessions.snapshot("Conn1").last_error == "Login failed"
    assert sessions.connected_names() == ["Conn2"]
    invalidated.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")


def test_connect_failure_after_a_disconnect_is_not_reported(controller):
    ctrl, mocks = controller
    loader = mocks["load"]
    loader.defer = True
    invalidated = MagicMock()
    ctrl.on_connection_invalidated(invalidated)
    on_failed = MagicMock()
    ctrl.connect("Conn1", on_failed)
    request = loader.requests[-1]

    # A user disconnect while the schema loads ends the attempt first.
    ctrl.disconnect("Conn1")
    request.on_failed(ConnectionError("Login failed"))
    request.on_loaded()

    on_failed.assert_not_called()
    invalidated.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    assert not request.is_current()
    assert mocks["sessions"].state("Conn1") == ConnectionState.DISCONNECTED
    assert mocks["sessions"].snapshot("Conn1").last_error is None


def test_load_of_a_superseded_connect_attempt_is_ignored(controller):
    ctrl, mocks = controller
    loader = mocks["load"]
    loader.defer = True
    connected = MagicMock()
    ctrl.on_connection_connected(connected)
    ctrl.connect("Conn1")
    first = loader.requests[-1]
    ctrl.disconnect("Conn1")
    ctrl.connect("Conn1")

    first.on_loaded()

    assert mocks["sessions"].state("Conn1") == ConnectionState.CONNECTING
    connected.assert_not_called()
    loader.finish(loader.requests[-1])
    connected.assert_called_once_with("Conn1")


def test_failed_resync_disconnects_the_connection(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    ctrl.connect("Conn2")
    connected = MagicMock()
    ctrl.on_connection_connected(connected)
    error = OSError("server went away")
    mocks["load"].error = error
    on_failed = MagicMock()

    ctrl.connect("Conn1", on_failed)

    on_failed.assert_called_once_with(error)
    assert mocks["sessions"].connected_names() == ["Conn2"]
    mocks["close"].assert_called_once_with("Conn1")
    connected.assert_not_called()


def test_refresh_reloads_a_connected_schema_without_connected_callbacks(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn1")
    generation = sessions.generation("Conn1")
    connected = MagicMock()
    ctrl.on_connection_connected(connected)
    mocks["load"].requests.clear()

    ctrl.refresh("Conn1")

    assert mocks["load"].calls() == [("Conn1", True, "db:schema:Conn1")]
    connected.assert_not_called()
    assert sessions.is_current("Conn1", generation)


@pytest.mark.parametrize("name", ["", "Conn2"])
def test_refresh_ignores_a_connection_that_is_not_connected(controller, name):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    mocks["load"].requests.clear()

    ctrl.refresh(name)

    assert mocks["load"].requests == []
    assert mocks["sessions"].connected_names() == ["Conn1"]


def test_failed_refresh_disconnects_before_reporting(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn1")
    ctrl.connect("Conn2")
    error = OSError("server went away")
    mocks["load"].error = error
    reported = []

    ctrl.refresh("Conn1", lambda exc: reported.append((exc, sessions.state("Conn1"))))

    assert reported == [(error, ConnectionState.DISCONNECTED)]
    assert sessions.connected_names() == ["Conn2"]
    mocks["close"].assert_called_once_with("Conn1")


def test_refresh_failure_after_a_disconnect_is_not_reported(controller):
    ctrl, mocks = controller
    loader = mocks["load"]
    ctrl.connect("Conn1")
    loader.defer = True
    on_failed = MagicMock()
    ctrl.refresh("Conn1", on_failed)
    request = loader.requests[-1]

    ctrl.disconnect("Conn1")
    ctrl.connect("Conn1")
    loader.finish(loader.requests[-1])
    request.on_failed(OSError("server went away"))

    on_failed.assert_not_called()
    assert mocks["sessions"].is_connected("Conn1")


def test_disconnect_closes_backend_when_an_invalidation_subscriber_fails(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    later = MagicMock()
    ctrl.on_connection_invalidated(MagicMock(side_effect=RuntimeError("view failed")))
    ctrl.on_connection_invalidated(later)

    ctrl.disconnect("Conn1")

    later.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    assert not mocks["sessions"].is_connected("Conn1")
