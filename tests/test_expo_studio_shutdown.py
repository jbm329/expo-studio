from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from expo_jbm329.app import expo_studio
from expo_jbm329.app.expo_studio import ExpoStudio

if TYPE_CHECKING:
    import pytest


def test_shutdown_tears_down_connection_sessions_before_closing_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = MagicMock()
    monkeypatch.setattr(expo_studio, "close_all_connections", calls.close_all_connections)
    window = SimpleNamespace(
        workbench_services=SimpleNamespace(
            connections=SimpleNamespace(shutdown=calls.connections_shutdown),
            schema=SimpleNamespace(schema_mgr=SimpleNamespace(clear_all=calls.clear_all)),
        ),
        services=SimpleNamespace(job_mgr=SimpleNamespace(shutdown=calls.job_mgr_shutdown)),
        ui_logger=None,
        _allow_close=False,
        close=calls.close,
    )

    ExpoStudio._finalize_shutdown_and_close(window)

    assert [name for name, _args, _kwargs in calls.mock_calls] == [
        "connections_shutdown",
        "clear_all",
        "close_all_connections",
        "job_mgr_shutdown",
        "close",
    ]
    assert window._allow_close is True
