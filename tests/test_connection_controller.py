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

    assert ctrl.active_connection is None
    assert ctrl.get_connection_names() == ["Conn1", "Conn2"]
    mocks["get_names"].assert_called_once_with()


def test_connect_updates_active_connection_and_callback(controller):
    ctrl, mocks = controller
    callback = MagicMock()
    ctrl.on_active_connection_changed(callback)

    ctrl.connect("Conn1")

    assert ctrl.active_connection == "Conn1"
    mocks["load"].assert_called_once_with("Conn1", False)
    callback.assert_called_once_with(None, "Conn1")


def test_connect_to_same_does_nothing(controller):
    ctrl, mocks = controller

    ctrl.connect("Conn1")
    mocks["load"].reset_mock()

    ctrl.connect("Conn1")

    mocks["load"].assert_not_called()
    assert ctrl.active_connection == "Conn1"


def test_disconnect_active_connection(controller):
    ctrl, mocks = controller
    callback = MagicMock()
    ctrl.on_active_connection_changed(callback)

    ctrl.connect("Conn1")
    ctrl.disconnect()

    assert ctrl.active_connection is None
    mocks["clear_cache"].assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    callback.assert_any_call("Conn1", None)


def test_disconnect_non_active_connection_does_not_clear_active_state(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    callback = MagicMock()
    ctrl.on_active_connection_changed(callback)

    ctrl.disconnect("Conn2")

    assert ctrl.active_connection == "Conn1"
    mocks["clear_cache"].assert_called_once_with("Conn2")
    mocks["close"].assert_called_once_with("Conn2")
    callback.assert_not_called()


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


@pytest.mark.parametrize("active", [True, False])
def test_invalidate_configuration_closes_backend_and_clears_schema(controller, active):
    ctrl, mocks = controller
    ctrl.connect("Conn1" if active else "Conn2")
    callback = MagicMock()
    ctrl.on_active_connection_changed(callback)
    ctrl.invalidate_configuration("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    mocks["clear_cache"].assert_called_once_with("Conn1")
    if active:
        assert ctrl.active_connection is None
        callback.assert_called_once_with("Conn1", None)
    else:
        assert ctrl.active_connection == "Conn2"
        callback.assert_not_called()


def test_invalidate_configuration_propagates_disposal_failure(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    mocks["close"].side_effect = RuntimeError("disposal failed")
    with pytest.raises(RuntimeError, match="disposal failed"):
        ctrl.invalidate_configuration("Conn1")
    assert ctrl.active_connection == "Conn1"


@pytest.mark.parametrize("operation", ["disconnect", "invalidate_configuration"])
@pytest.mark.parametrize("active", [True, False])
def test_invalidation_notifies_before_backend_close_for_every_connection(controller, operation, active):
    ctrl, mocks = controller
    ctrl.connect("Conn1" if active else "Conn2")
    seen = []
    ctrl.on_connection_invalidated(lambda name: seen.append((name, mocks["close"].call_count)))
    getattr(ctrl, operation)("Conn1")
    assert seen == [("Conn1", 0)]


def test_switching_active_connection_does_not_invalidate_properties(controller):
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


def test_connecting_a_connected_non_active_connection_keeps_its_session(controller):
    ctrl, mocks = controller
    sessions = mocks["sessions"]
    ctrl.connect("Conn1")
    generation = sessions.generation("Conn1")
    ctrl.connect("Conn2")
    mocks["load"].reset_mock()

    ctrl.connect("Conn1")

    mocks["load"].assert_called_once_with("Conn1", False)
    assert ctrl.active_connection == "Conn1"
    assert sessions.is_current("Conn1", generation)
    assert sessions.is_connected("Conn1")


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

    assert ctrl.active_connection == "Conn2"
    assert sessions.snapshot("Conn1").last_error == "Login failed"
    assert sessions.connected_names() == ["Conn2"]
    invalidated.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")


def test_failed_connect_after_loader_disconnect_tears_down_once(controller):
    ctrl, mocks = controller
    invalidated = MagicMock()
    ctrl.on_connection_invalidated(invalidated)

    def failing_loader(name: str, _force_refresh: bool) -> None:
        # Mirrors SchemaController, which disconnects before re-raising.
        ctrl.disconnect(name)
        msg = "Login failed"
        raise ConnectionError(msg)

    ctrl.bind_schema_loader(failing_loader)

    with pytest.raises(ConnectionError):
        ctrl.connect("Conn1")

    invalidated.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    assert mocks["sessions"].snapshot("Conn1").last_error is None


def test_disconnect_closes_backend_when_an_invalidation_subscriber_fails(controller):
    ctrl, mocks = controller
    ctrl.connect("Conn1")
    later = MagicMock()
    ctrl.on_connection_invalidated(MagicMock(side_effect=RuntimeError("view failed")))
    ctrl.on_connection_invalidated(later)

    ctrl.disconnect("Conn1")

    later.assert_called_once_with("Conn1")
    mocks["close"].assert_called_once_with("Conn1")
    assert ctrl.active_connection is None
