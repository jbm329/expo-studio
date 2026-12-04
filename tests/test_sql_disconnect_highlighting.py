from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtGui import QColor, QTextDocument

from expo_jbm329.db.sql_analysis import sqlglot_dialect
from expo_jbm329.workbench.highlighter.sql_highlighter import SqlHighlighter, Theme
from expo_jbm329.workbench.theme.themes import builtins
from expo_jbm329.workbench.theme.themes.json_loader import load_theme_from_json


@pytest.fixture(params=["light", "dark", "vscode-dark"])
def disconnect_theme(request: pytest.FixtureRequest) -> Theme:
    if request.param == "light":
        return builtins.LIGHT_THEME
    if request.param == "dark":
        return builtins.DARK_THEME
    theme_path = Path(builtins.__file__).parent / "custom" / "vscode_dark_plus.json"
    return load_theme_from_json(theme_path)


def document_color(document: QTextDocument, fragment: str) -> QColor | None:
    text = document.toPlainText()
    start = text.index(fragment)
    layout = document.firstBlock().layout()
    assert layout is not None
    matches = [
        item.format.foreground().color()
        for item in layout.formats()
        if item.start <= start and item.start + item.length >= start + len(fragment)
    ]
    assert len(matches) <= 1
    return matches[0] if matches else None


@pytest.mark.parametrize(
    ("engine", "quoted_column", "quoted_table", "string_literal"),
    [
        ("mssql", "[quoted_col]", "[quoted_table]", "'text'"),
        ("postgresql", '"quoted_col"', '"quoted_table"', "'text'"),
        ("mysql", "`quoted_col`", "`quoted_table`", '"text"'),
        ("mariadb", "`quoted_col`", "`quoted_table`", '"text"'),
        ("sqlite", '"quoted_col"', '"quoted_table"', "'text'"),
        ("duckdb", '"quoted_col"', '"quoted_table"', "'text'"),
        ("oracle", '"quoted_col"', '"quoted_table"', "'text'"),
        (None, '"quoted_col"', '"quoted_table"', "'text'"),
        ("unknown", '"quoted_col"', '"quoted_table"', "'text'"),
    ],
)
def test_schema_highlighting_transition_on_real_document(
    disconnect_theme: Theme,
    engine: str | None,
    quoted_column: str,
    quoted_table: str,
    string_literal: str,
) -> None:
    text = f"SELECT known_col, {quoted_column}, COUNT(*), {string_literal} FROM known_table JOIN {quoted_table} ON 1 = 1 -- comment"
    document = QTextDocument()
    highlighter = SqlHighlighter(document, theme=disconnect_theme, dialect=sqlglot_dialect(engine))
    document.setPlainText(text)
    highlighter.set_schema_names(["known_table", "quoted_table"], ["known_col", "quoted_col"])

    def assert_schema_colors() -> None:
        assert document_color(document, "known_col") == disconnect_theme.column_ident
        assert document_color(document, quoted_column) == disconnect_theme.column_ident
        assert document_color(document, "known_table") == disconnect_theme.table_ident
        assert document_color(document, quoted_table) == disconnect_theme.table_ident

    def assert_lexical_colors() -> None:
        assert document_color(document, "SELECT") == disconnect_theme.kw
        assert document_color(document, "COUNT") == disconnect_theme.func
        assert document_color(document, string_literal) == disconnect_theme.string
        assert document_color(document, "-- comment") == disconnect_theme.comment
        assert document.toPlainText() == text

    assert_schema_colors()
    assert_lexical_colors()

    highlighter.set_disconnected(True)
    highlighter.set_schema_names([], [])

    assert document_color(document, "known_col") is None
    assert document_color(document, "known_table") is None
    assert document_color(document, quoted_column) is None
    assert document_color(document, quoted_table) is None
    assert_lexical_colors()
    assert highlighter.dialect == sqlglot_dialect(engine)

    highlighter.set_disconnected(False)
    highlighter.set_schema_names(["known_table", "quoted_table"], ["known_col", "quoted_col"])
    assert_schema_colors()
    assert_lexical_colors()


def test_vscode_dark_quoted_column_color_does_not_change_when_schema_is_cleared() -> None:
    theme_path = Path(builtins.__file__).parent / "custom" / "vscode_dark_plus.json"
    theme = load_theme_from_json(theme_path)
    assert theme.column_ident == theme.quoted_ident
    assert theme.column_ident == theme.bracketed_ident


def test_unbound_and_connected_empty_schema_keep_quoted_identifier_format() -> None:
    document = QTextDocument()
    highlighter = SqlHighlighter(document, theme=builtins.LIGHT_THEME)
    document.setPlainText('SELECT "quoted_col"')
    highlighter.set_schema_names([], [])
    highlighter.rehighlight()
    assert document_color(document, '"quoted_col"') == builtins.LIGHT_THEME.quoted_ident

    highlighter.set_disconnected(True)
    assert document_color(document, '"quoted_col"') is None
    highlighter.set_disconnected(False)
    assert document_color(document, '"quoted_col"') == builtins.LIGHT_THEME.quoted_ident


def test_disconnected_rehighlights_only_when_state_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    document = QTextDocument()
    highlighter = SqlHighlighter(document, theme=builtins.LIGHT_THEME)
    calls: list[bool] = []
    monkeypatch.setattr(highlighter, "rehighlight", lambda: calls.append(True))
    highlighter.set_disconnected(False)
    highlighter.set_disconnected(True)
    highlighter.set_disconnected(True)
    highlighter.set_disconnected(False)
    assert calls == [True, True]


def test_disconnected_format_survives_schema_and_theme_changes() -> None:
    document = QTextDocument()
    highlighter = SqlHighlighter(document, theme=builtins.LIGHT_THEME, dialect="sqlite")
    document.setPlainText('SELECT "quoted_col", known_col')
    highlighter.set_schema_names([], ["quoted_col", "known_col"])
    highlighter.set_disconnected(True)
    highlighter.set_theme(builtins.DARK_THEME)
    highlighter.set_schema_names([], ["quoted_col", "known_col", "another_col"])

    assert document_color(document, '"quoted_col"') is None
    assert document_color(document, "known_col") is None
    assert document_color(document, "SELECT") == builtins.DARK_THEME.kw
    highlighter.set_disconnected(False)
    assert document_color(document, '"quoted_col"') == builtins.DARK_THEME.column_ident
    assert document_color(document, "known_col") == builtins.DARK_THEME.column_ident
