import json

import httpx
import pytest

from expo_jbm329.services.rest.scb.service import (
    ScbQueryBuilder,
    ScbQueryError,
    ScbSelection,
)


def test_build_query_includes_value_codes_and_codelists():
    selections = [
        ScbSelection("Region", ("01", "03"), codelist="vs_CKM02Län"),
        ScbSelection("Tid", ("2026M01", "2026M02"), codelist="vs_Manad"),
    ]

    params = ScbQueryBuilder().build(
        table_id="TAB6471",
        selections=selections,
        lang="sv",
    )

    assert params["lang"] == "sv"
    assert "outputFormat" not in params
    assert params["valueCodes[Region]"] == "01,03"
    assert params["codelist[Region]"] == "vs_CKM02Län"
    assert params["valueCodes[Tid]"] == "2026M01,2026M02"
    assert params["codelist[Tid]"] == "vs_Manad"


def test_build_query_rejects_empty_table_id():
    with pytest.raises(ScbQueryError, match="table id"):
        ScbQueryBuilder().build(table_id=" ", selections=[ScbSelection("Kon", ("1",))])


def test_build_query_rejects_empty_selection_values():
    with pytest.raises(ScbQueryError, match="values"):
        ScbSelection("Alder", (), codelist="vs_Alder")


def test_build_query_rejects_too_many_selected_cells():
    selections = [
        ScbSelection("Region", tuple(str(code) for code in range(1, 201))),
        ScbSelection("Alder", ("0-19", "20+", "20-64", "20-65", "65+", "66+")),
        ScbSelection("Tid", tuple(str(year) for year in range(2012, 2025))),
    ]

    with pytest.raises(ScbQueryError, match="maximum allowed number of selected cells"):
        ScbQueryBuilder().build(table_id="TAB1126", selections=selections, lang="sv")


@pytest.mark.parametrize(("lang", "expected_lang"), [("sv", "sv"), ("en", "en"), (" en ", "en"), (" ", "sv")])
def test_build_post_request_preserves_selections_and_codelists(lang: str, expected_lang: str) -> None:
    request = ScbQueryBuilder().build_post_request(
        name=" Population ",
        table_id=" TAB6471 ",
        selections=[
            ScbSelection(" Region ", (" 03 ", "01"), codelist=" vs_CKM02Län "),
            ScbSelection("Tid", ("2026M02", "2026M01")),
        ],
        lang=lang,
    )

    assert request.name == "Population"
    assert request.method == "POST"
    assert request.url == "https://statistikdatabasen.scb.se/api/v2/tables/TAB6471/data"
    assert request.query_params == {"lang": expected_lang}
    assert request.json_body == {
        "selection": [
            {"variableCode": "Region", "valueCodes": ["03", "01"], "codelist": "vs_CKM02Län"},
            {"variableCode": "Tid", "valueCodes": ["2026M02", "2026M01"]},
        ],
    }


@pytest.mark.parametrize("name", ["", " "])
def test_build_post_request_rejects_empty_name(name: str) -> None:
    with pytest.raises(ValueError, match="name must not be empty"):
        ScbQueryBuilder().build_post_request(
            name=name,
            table_id="TAB6471",
            selections=[ScbSelection("Kon", ("1",))],
        )


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    ("table_id", "selections", "message"),
    [
        (" ", [ScbSelection("Kon", ("1",))], "table id"),
        ("TAB6471", [], "At least one SCB selection"),
        ("TAB6471", [ScbSelection("Kon", ("1",)), ScbSelection("Kon", ("2",))], "Duplicate SCB selection"),
    ],
)
def test_builders_share_selection_validation(
    method: str,
    table_id: str,
    selections: list[ScbSelection],
    message: str,
) -> None:
    builder = ScbQueryBuilder()
    with pytest.raises(ScbQueryError, match=message):
        if method == "POST":
            builder.build_post_request(name="Example", table_id=table_id, selections=selections)
        else:
            builder.build(table_id=table_id, selections=selections)


@pytest.mark.parametrize("values", [(), ("", " ")])
def test_selection_rejects_blank_values(values: tuple[str, ...]) -> None:
    with pytest.raises(ScbQueryError, match="values"):
        ScbSelection("Region", values)


def test_selection_rejects_blank_variable() -> None:
    with pytest.raises(ScbQueryError, match="variable name"):
        ScbSelection(" ", ("01",))


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("cell_count", [10_000, 10_001])
def test_builders_enforce_exact_cell_limit(method: str, cell_count: int) -> None:
    builder = ScbQueryBuilder()
    selections = [ScbSelection("Region", tuple(f"{code:05}" for code in range(cell_count)))]

    if cell_count > builder.MAX_SELECTED_CELLS:
        with pytest.raises(ScbQueryError, match="maximum allowed number of selected cells"):
            if method == "POST":
                builder.build_post_request(name="Example", table_id="TAB6471", selections=selections)
            else:
                builder.build(table_id="TAB6471", selections=selections)
        return

    if method == "POST":
        request = builder.build_post_request(name="Example", table_id="TAB6471", selections=selections)
        assert request.json_body == {
            "selection": [{"variableCode": "Region", "valueCodes": list(selections[0].values)}],
        }
    else:
        params = builder.build(table_id="TAB6471", selections=selections)
        assert params["valueCodes[Region]"] == ",".join(selections[0].values)


def test_build_post_request_keeps_large_selection_out_of_url() -> None:
    builder = ScbQueryBuilder()
    codes = tuple(f"{code:04}" for code in range(400))
    selections = (ScbSelection("Region", codes), ScbSelection("Kon", ("1", "2")))
    request = builder.build_post_request(name="Large selection", table_id="TAB6473", selections=selections)
    get_request = httpx.Request(
        "GET",
        builder.table_url("TAB6473"),
        params=builder.build(table_id="TAB6473", selections=selections),
    )
    post_request = httpx.Request(
        request.method,
        request.url,
        params=request.query_params,
        json=request.json_body,
    )

    assert len(get_request.url.query) > 2048
    assert len(post_request.url.query) <= 2048
    assert post_request.url.query == b"lang=sv"
    assert json.loads(post_request.content) == {
        "selection": [
            {"variableCode": "Region", "valueCodes": list(codes)},
            {"variableCode": "Kon", "valueCodes": ["1", "2"]},
        ],
    }
