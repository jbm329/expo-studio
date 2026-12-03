from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from expo_jbm329.services.connection_session_service import (
    ConnectionChangeReason,
    ConnectionSessionService,
    ConnectionState,
    ConnectionStateChange,
)
from expo_jbm329.workbench.controllers.connection_controller import ConnectionController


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
    load_schema = MagicMock()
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
    mocks["load"].assert_called_once_with("Conn1", False)
    callback.assert_called_once_with("Conn1")


def test_connect_to_connected_connection_resyncs_without_new_session(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    callback = MagicMock()
    ctrl.connect("Conn1")
    generation = sessions.generation("Conn1")
    ctrl.on_connection_connected(callback)
    mocks["load"].reset_mock()

    ctrl.connect("Conn1")

    mocks["load"].assert_called_once_with("Conn1", False)
    callback.assert_called_once_with("Conn1")
    assert sessions.is_current("Conn1", generation)


def test_connect_while_connecting_is_ignored(controller):
    ctrl, mocks = controller
    callback = MagicMock()
    ctrl.on_connection_connected(callback)

    def reentrant_loader(name: str, _force_refresh: bool) -> None:
        ctrl.connect(name)

    ctrl.bind_schema_loader(reentrant_loader)

    ctrl.connect("Conn1")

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
    mocks["load"].reset_mock()

    ctrl.connect("Conn1")

    mocks["load"].assert_called_once_with("Conn1", False)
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


def test_failed_connect_tears_down_the_owner_session(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn2")
    invalidated = MagicMock()
    ctrl.on_connection_invalidated(invalidated)
    mocks["load"].side_effect = ConnectionError("Login failed")

    with pytest.raises(ConnectionError, match="Login failed"):
        ctrl.connect("Conn1")

    assert sessions.snapshot("Conn1").last_error == "Login failed"
    assert sessions.connected_names() == ["Conn2"]
    invalidated.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")


def test_failed_connect_after_loader_disconnect_tears_down_once(controller):
    ctrl, mocks = controller
    invalidated = MagicMock()
    ctrl.on_connection_invalidated(invalidated)

    def failing_loader(name: str, _force_refresh: bool) -> None:
        # A user disconnect while the schema loads ends the attempt first.
        ctrl.disconnect(name)
        msg = "Login failed"
        raise ConnectionError(msg)

    ctrl.bind_schema_loader(failing_loader)

    with pytest.raises(ConnectionError):
        ctrl.connect("Conn1")

    invalidated.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    assert mocks["sessions"].snapshot("Conn1").last_error is None


def test_failed_resync_disconnects_the_connection(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    ctrl.connect("Conn2")
    connected = MagicMock()
    ctrl.on_connection_connected(connected)
    mocks["load"].side_effect = OSError("server went away")

    with pytest.raises(OSError, match="server went away"):
        ctrl.connect("Conn1")

    assert mocks["sessions"].connected_names() == ["Conn2"]
    mocks["close"].assert_called_once_with("Conn1")
    connected.assert_not_called()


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
