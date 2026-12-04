"""Persistence and compatibility of the editor-on-connect preference."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from expo_jbm329.app.settings import config_store
from expo_jbm329.app.settings.json_types import object_or_empty

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def settings_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate settings storage and its cache for each test."""
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config_store, "get_settings_path", lambda: path)
    monkeypatch.setattr(config_store, "_settings_cache", None)
    return path


def test_missing_settings_default_to_open_editor_on_connect(settings_path: Path) -> None:
    settings = config_store.load_settings()

    assert object_or_empty(settings.get("workbench"))["open_editor_on_connect"] is True
    assert settings_path.is_file()


def test_existing_settings_default_to_open_editor_and_preserve_other_values(settings_path: Path) -> None:
    settings_path.write_text(
        json.dumps({"workbench": {"gen_top_n": 42, "custom_setting": "keep"}, "custom_block": {"value": 7}}),
        encoding="utf-8",
    )

    settings = config_store.load_settings()
    workbench = object_or_empty(settings.get("workbench"))

    assert workbench["open_editor_on_connect"] is True
    assert workbench["gen_top_n"] == 42
    assert workbench["custom_setting"] == "keep"
    assert settings["custom_block"] == {"value": 7}


@pytest.mark.parametrize("enabled", [True, False])
def test_preference_round_trips(enabled: bool, settings_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = config_store.load_settings()
    workbench = object_or_empty(settings.get("workbench"))
    workbench["open_editor_on_connect"] = enabled
    workbench["custom_setting"] = "keep"
    config_store.save_settings(settings)
    monkeypatch.setattr(config_store, "_settings_cache", None)

    reloaded = config_store.load_settings()
    reloaded_workbench = object_or_empty(reloaded.get("workbench"))
    assert reloaded_workbench["open_editor_on_connect"] is enabled
    assert reloaded_workbench["custom_setting"] == "keep"


@pytest.mark.parametrize(
    ("value", "expected"),
    [(True, True), (False, False), (" yes ", True), ("false", False), (1, True), (0, False), (None, True)],
)
def test_preference_is_normalized_on_load(settings_path: Path, value: object, expected: bool) -> None:
    settings_path.write_text(json.dumps({"workbench": {"open_editor_on_connect": value}}), encoding="utf-8")

    settings = config_store.load_settings()

    assert object_or_empty(settings.get("workbench"))["open_editor_on_connect"] is expected
