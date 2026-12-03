from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QDialog

from expo_jbm329.gui.dialogs.rest import scb_browser_dialog
from expo_jbm329.gui.dialogs.rest.scb_browser_dialog import ScbBrowserDialog
from expo_jbm329.gui.dialogs.service.null_dialog_service import NullDialogService
from expo_jbm329.services.rest.scb.browser import (
    ScbTableMetadata,
    ScbTableSummary,
    ScbVariable,
    ScbVariableValue,
)


@pytest.mark.parametrize("lang", ["sv", "en"])
def test_apply_returns_post_request(monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    metadata = ScbTableMetadata(
        table_id="TAB6473",
        label="Example",
        variables=(
            ScbVariable(
                name="Region",
                label="Region",
                display_name="Region",
                values=(ScbVariableValue("01", "First"), ScbVariableValue("03", "Second")),
            ),
            ScbVariable(
                name="Tid",
                label="Time",
                display_name="Time",
                values=(ScbVariableValue("2026M09", "2026M09"),),
            ),
        ),
    )

    def fake_fetch_tables(**kwargs: object) -> list[ScbTableSummary]:
        return [ScbTableSummary("TAB6473", "Example")]

    def fake_fetch_metadata(**kwargs: object) -> ScbTableMetadata:
        return metadata

    monkeypatch.setattr(scb_browser_dialog, "fetch_scb_tables", fake_fetch_tables)
    monkeypatch.setattr(scb_browser_dialog, "fetch_scb_table_metadata", fake_fetch_metadata)
    dialog = ScbBrowserDialog(dialogs=NullDialogService())
    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData(lang))
    dialog._selected_codes = {"Region": ["03", "01"], "Tid": ["2026M09"]}

    dialog._apply()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.get_result() == {
        "url": "https://statistikdatabasen.scb.se/api/v2/tables/TAB6473/data",
        "method": "POST",
        "query_params": {"lang": lang},
        "json_body": {
            "selection": [
                {"variableCode": "Region", "valueCodes": ["03", "01"]},
                {"variableCode": "Tid", "valueCodes": ["2026M09"]},
            ],
        },
    }
