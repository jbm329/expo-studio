from __future__ import annotations

import json

import pytest
from PyQt6.QtWidgets import QListWidgetItem

from expo_jbm329.app.settings.rest_connection_editor import RestConnectionEditor
from expo_jbm329.gui.dialogs.service.null_dialog_service import NullDialogService
from expo_jbm329.services.rest.registry import RestConnectionRegistry
from expo_jbm329.services.rest.scb.service import ScbQueryBuilder, ScbSelection


def make_editor() -> RestConnectionEditor:
    editor = RestConnectionEditor(dialogs=NullDialogService())
    editor.show()
    return editor


def test_on_auth_changed_enables_basic_fields_only():
    editor = make_editor()

    editor.auth_combo.setCurrentIndex(editor.auth_combo.findData("basic"))
    editor.on_auth_changed()

    assert editor.username_edit.isEnabled() is True
    assert editor.password_edit.isEnabled() is True
    assert editor.auth_section.body.isVisible() is True
    assert editor.token_edit.isEnabled() is False
    assert editor.auth_widget.form_layout.labelForField(editor.token_edit).isVisible() is False
    assert editor.api_key_name_edit.isEnabled() is False


def test_on_auth_changed_enables_api_key_fields_only():
    editor = make_editor()

    editor.auth_combo.setCurrentIndex(editor.auth_combo.findData("api_key"))
    editor.on_auth_changed()

    assert editor.api_key_name_edit.isEnabled() is True
    assert editor.api_key_value_edit.isEnabled() is True
    assert editor.api_key_location_combo.isEnabled() is True
    assert editor.auth_section.body.isVisible() is True
    assert editor.token_edit.isEnabled() is False
    assert editor.username_edit.isEnabled() is False
    assert editor.auth_widget.form_layout.labelForField(editor.username_edit).isVisible() is False


def test_gather_form_serializes_basic_auth():
    editor = make_editor()
    editor.url_edit.setText("https://example.com")
    editor.auth_combo.setCurrentIndex(editor.auth_combo.findData("basic"))
    editor.username_edit.setText("alice")
    editor.password_edit.setText("secret")

    cfg = editor._gather_form()

    assert cfg["auth"] == {
        "type": "basic",
        "username": "alice",
        "password": "secret",
    }


def test_gather_form_serializes_api_key_auth():
    editor = make_editor()
    editor.url_edit.setText("https://example.com")
    editor.auth_combo.setCurrentIndex(editor.auth_combo.findData("api_key"))
    editor.api_key_name_edit.setText("X-API-Key")
    editor.api_key_value_edit.setText("secret")
    editor.api_key_location_combo.setCurrentIndex(editor.api_key_location_combo.findData("query"))

    cfg = editor._gather_form()

    assert cfg["auth"] == {
        "type": "api_key",
        "api_key_name": "X-API-Key",
        "api_key_value": "secret",
        "api_key_location": "query",
    }


def test_gather_form_rejects_invalid_headers_json():
    editor = make_editor()
    editor.url_edit.setText("https://example.com")
    editor.headers_edit.setText("not json")

    try:
        editor._gather_form()
    except ValueError as exc:
        assert "Headers" in str(exc)
    else:
        raise AssertionError("Expected ValueError")  # noqa: TRY003


def test_save_changes_persists_valid_api_key_auth(monkeypatch):
    editor = make_editor()
    editor.data = {
        "Example": {
            "url": "",
            "headers": {},
            "query_params": {},
            "response_path": "",
            "auth": {"type": "none"},
            "pagination": {"type": "none"},
        }
    }
    editor.list_widget.addItem(QListWidgetItem("Example"))
    editor.on_selection_changed(editor.list_widget.item(0))
    editor.list_widget.setCurrentRow(0)
    editor.url_edit.setText("https://example.com")
    editor.auth_combo.setCurrentIndex(editor.auth_combo.findData("api_key"))
    editor.api_key_name_edit.setText("X-API-Key")
    editor.api_key_value_edit.setText("secret")
    editor.api_key_location_combo.setCurrentIndex(editor.api_key_location_combo.findData("header"))

    written: dict[str, dict] = {}

    def fake_write_rest_connections(value: dict[str, dict]) -> None:
        written.update(value)

    monkeypatch.setattr(
        "expo_jbm329.app.settings.rest_connection_editor.write_rest_connections",
        fake_write_rest_connections,
    )

    editor.save_changes()

    assert editor.data["Example"]["auth"]["type"] == "api_key"
    assert written["Example"]["auth"] == {
        "type": "api_key",
        "api_key_name": "X-API-Key",
        "api_key_value": "secret",
        "api_key_location": "header",
    }


def test_on_pagination_changed_enables_page_number_fields_only():
    editor = make_editor()

    editor.pagination_combo.setCurrentIndex(editor.pagination_combo.findData("page_number"))
    editor.on_pagination_changed()

    assert editor.page_param_edit.isEnabled() is True
    assert editor.start_page_edit.isEnabled() is True
    assert editor.page_size_param_edit.isEnabled() is True
    assert editor.page_size_edit.isEnabled() is True
    assert editor.max_pages_edit.isEnabled() is True
    assert editor.pagination_section.body.isVisible() is True


def test_on_auth_changed_hides_auth_section_when_none_selected():
    editor = make_editor()

    editor.auth_combo.setCurrentIndex(editor.auth_combo.findData("none"))
    editor.on_auth_changed()

    assert editor.auth_section.body.isVisible() is False
    assert editor.auth_section.toggle.isChecked() is False


def test_on_pagination_changed_hides_pagination_section_when_none_selected():
    editor = make_editor()

    editor.pagination_combo.setCurrentIndex(editor.pagination_combo.findData("none"))
    editor.on_pagination_changed()

    assert editor.pagination_section.body.isVisible() is False
    assert editor.pagination_section.toggle.isChecked() is False


def test_gather_form_serializes_page_number_pagination():
    editor = make_editor()
    editor.url_edit.setText("https://example.com")
    editor.pagination_combo.setCurrentIndex(editor.pagination_combo.findData("page_number"))
    editor.page_param_edit.setText("page")
    editor.start_page_edit.setText("2")
    editor.page_size_param_edit.setText("limit")
    editor.page_size_edit.setText("50")
    editor.max_pages_edit.setText("10")

    cfg = editor._gather_form()

    assert cfg["pagination"] == {
        "type": "page_number",
        "page_param": "page",
        "start_page": 2,
        "page_size_param": "limit",
        "page_size": 50,
        "max_pages": 10,
    }


def test_save_changes_persists_valid_page_number_pagination(monkeypatch):
    editor = make_editor()
    editor.data = {
        "Example": {
            "url": "",
            "headers": {},
            "query_params": {},
            "response_path": "",
            "auth": {"type": "none"},
            "pagination": {"type": "none"},
        }
    }
    editor.list_widget.addItem(QListWidgetItem("Example"))
    editor.on_selection_changed(editor.list_widget.item(0))
    editor.list_widget.setCurrentRow(0)
    editor.url_edit.setText("https://example.com")
    editor.pagination_combo.setCurrentIndex(editor.pagination_combo.findData("page_number"))
    editor.page_param_edit.setText("page")
    editor.start_page_edit.setText("2")
    editor.page_size_param_edit.setText("limit")
    editor.page_size_edit.setText("50")
    editor.max_pages_edit.setText("10")

    written: dict[str, dict] = {}

    def fake_write_rest_connections(value: dict[str, dict]) -> None:
        written.update(value)

    monkeypatch.setattr(
        "expo_jbm329.app.settings.rest_connection_editor.write_rest_connections",
        fake_write_rest_connections,
    )

    editor.save_changes()

    assert written["Example"]["pagination"] == {
        "type": "page_number",
        "page_param": "page",
        "start_page": 2,
        "page_size_param": "limit",
        "page_size": 50,
        "max_pages": 10,
    }


@pytest.mark.parametrize("initial_method", ["GET", "POST"])
def test_open_scb_browser_applies_generated_query(monkeypatch: pytest.MonkeyPatch, initial_method: str) -> None:
    editor = make_editor()
    editor.method_combo.setCurrentIndex(editor.method_combo.findData(initial_method))
    if initial_method == "POST":
        editor.body_edit.setPlainText('{"stale": true}')
    editor.params_edit.setPlainText('{"valueCodes[Old]": "old"}')
    editor.headers_edit.setText('{"X-Test": "preserved"}')
    editor.response_path_edit.setText("data")
    editor.auth_combo.setCurrentIndex(editor.auth_combo.findData("bearer"))
    editor.token_edit.setText("example-token")
    editor.pagination_combo.setCurrentIndex(editor.pagination_combo.findData("page_number"))
    editor.page_param_edit.setText("page")
    editor.start_page_edit.setText("1")
    editor.list_widget.addItem(QListWidgetItem("My connection"))
    body = {"selection": [{"variableCode": "Region", "valueCodes": ["01", "03"]}]}

    class FakeDialog:
        def __init__(self, parent: object = None, dialogs: object = None) -> None:
            self.parent = parent
            self.dialogs = dialogs

        def exec(self):
            return 1

        def get_result(self):
            return {
                "url": "https://statistikdatabasen.scb.se/api/v2/tables/TAB6471/data",
                "method": "POST",
                "query_params": {"lang": "sv"},
                "json_body": body,
            }

    monkeypatch.setattr(
        "expo_jbm329.app.settings.rest_connection_editor.ScbBrowserDialog",
        FakeDialog,
    )

    editor.open_scb_browser()

    assert editor.url_edit.text() == "https://statistikdatabasen.scb.se/api/v2/tables/TAB6471/data"
    assert editor.method_combo.currentData() == "POST"
    assert editor.body_edit.isVisible()
    assert json.loads(editor.params_edit.toPlainText()) == {"lang": "sv"}
    assert json.loads(editor.body_edit.toPlainText()) == body
    config = editor._build_request_config(name="My connection")
    assert config.name == "My connection"
    assert config.method == "POST"
    assert config.json_body == body
    assert config.query_params == {"lang": "sv"}
    assert config.headers == {"X-Test": "preserved"}
    assert config.response_path == "data"
    assert config.auth is not None
    assert config.auth.type == "bearer"
    assert config.auth.token == "example-token"
    assert config.pagination is not None
    assert config.pagination.type == "page_number"
    assert config.pagination.page_param == "page"
    item = editor.list_widget.item(0)
    assert item is not None
    assert item.text() == "My connection"


def test_cancel_scb_browser_preserves_editor(monkeypatch: pytest.MonkeyPatch) -> None:
    editor = make_editor()
    editor.url_edit.setText("https://example.com")
    editor.method_combo.setCurrentIndex(editor.method_combo.findData("POST"))
    editor.body_edit.setPlainText('{"original": true}')
    editor.params_edit.setPlainText('{"page": "1"}')
    original = editor._gather_form()

    class CancelledDialog:
        def __init__(self, parent: object = None, dialogs: object = None) -> None:
            pass

        def exec(self) -> int:
            return 0

        def get_result(self) -> None:
            pytest.fail("Cancelled dialog must not be applied")

    monkeypatch.setattr(
        "expo_jbm329.app.settings.rest_connection_editor.ScbBrowserDialog",
        CancelledDialog,
    )

    editor.open_scb_browser()

    assert editor._gather_form() == original


def test_saved_scb_get_connection_is_not_converted() -> None:
    editor = make_editor()
    params = {"lang": "sv", "valueCodes[Region]": "01,03"}
    editor.data = {
        "Saved GET": {
            "url": "https://statistikdatabasen.scb.se/api/v2/tables/TAB6471/data",
            "method": "GET",
            "query_params": params,
        },
    }
    editor.list_widget.addItem(QListWidgetItem("Saved GET"))
    editor.list_widget.setCurrentRow(0)

    config = editor._build_request_config(name="Saved GET")

    assert config.method == "GET"
    assert config.query_params == params
    assert config.json_body is None


def test_generated_scb_post_survives_save_editor_reload_and_registry_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    request = ScbQueryBuilder().build_post_request(
        name="My SCB connection",
        table_id="TAB6473",
        lang="en",
        selections=[
            ScbSelection("Region", tuple(f"{code:04}" for code in range(400)), codelist="example"),
            ScbSelection("Kon", ("1", "2")),
        ],
    )
    editor = make_editor()
    editor.data = {request.name: {"url": ""}}
    editor.list_widget.addItem(QListWidgetItem(request.name))
    editor.list_widget.setCurrentRow(0)
    editor._apply_helper_result({
        "url": request.url,
        "method": request.method,
        "query_params": dict(request.query_params),
        "json_body": request.json_body,
    })
    written: dict[str, dict[str, object]] = {}

    def fake_write(value: dict[str, dict[str, object]]) -> None:
        written.update(json.loads(json.dumps(value)))

    monkeypatch.setattr("expo_jbm329.app.settings.rest_connection_editor.write_rest_connections", fake_write)

    editor.save_changes()

    saved = written[request.name]
    assert saved["method"] == "POST"
    assert saved["json_body"] == request.json_body
    assert saved["query_params"] == {"lang": "en"}
    reloaded = make_editor()
    reloaded.data = written
    reloaded.list_widget.addItem(QListWidgetItem(request.name))
    reloaded.list_widget.setCurrentRow(0)
    reloaded_request = reloaded._build_request_config(name=request.name)
    assert reloaded_request.method == "POST"
    assert reloaded_request.json_body == request.json_body
    assert reloaded_request.query_params == request.query_params
    assert reloaded_request.url == request.url

    registry = RestConnectionRegistry()
    registry.reload_user_connections(written)
    entry = registry.get(request.name)
    assert entry is not None
    assert entry.request.method == "POST"
    assert entry.request.url == request.url
    assert entry.request.json_body == request.json_body
    assert entry.request.query_params == request.query_params
