from __future__ import annotations

import json

import httpx
import pandas as pd
import pytest

from expo_jbm329.services.job_result import JobResult
from expo_jbm329.services.rest.models import RestPaginationConfig, RestRequestConfig
from expo_jbm329.services.rest.rest_job import fetch_rest_dataset
from expo_jbm329.services.rest.scb.service import ScbQueryBuilder, ScbSelection


def test_fetch_rest_dataset_cancellation(monkeypatch):
    cfg = RestRequestConfig(name="Example", url="https://example.com", json_body=None)
    result = fetch_rest_dataset(cfg, cancel_cb=lambda: True)

    assert isinstance(result, JobResult)
    assert result.cancelled is True


def test_fetch_rest_dataset_success(monkeypatch):
    cfg = RestRequestConfig(name="Example", url="https://example.com", json_body=None, response_path="items")
    monkeypatch.setattr(
        "expo_jbm329.services.rest.rest_job.fetch_json_pages",
        lambda *args, **kwargs: ([{"items": [{"a": 1}]}], 0.1),
    )

    result = fetch_rest_dataset(cfg)

    assert result.ok is True
    assert isinstance(result.data, pd.DataFrame)
    assert list(result.data.columns) == ["a"]


def test_generated_large_scb_post_loads_json_stat_dataset(monkeypatch: pytest.MonkeyPatch) -> None:
    codes = tuple(f"{code:04}" for code in range(312))
    periods = tuple(f"{2025 + month // 12}M{month % 12 + 1:02}" for month in range(16))
    selections = [
        ScbSelection("Region", codes),
        ScbSelection("Forandringar", ("100",)),
        ScbSelection("Kon", ("1", "2")),
        ScbSelection("ContentsCode", ("000007SR",)),
        ScbSelection("Tid", periods),
    ]
    config = ScbQueryBuilder().build_post_request(name="Population", table_id="TAB6473", selections=selections)
    cell_count = 312 * 2 * 16
    captured: list[httpx.Request] = []
    dataset = {
        "version": "2.0",
        "class": "dataset",
        "id": [selection.variable for selection in selections],
        "size": [len(selection.values) for selection in selections],
        "dimension": {
            selection.variable: {
                "label": selection.variable,
                "category": {
                    "index": {code: index for index, code in enumerate(selection.values)},
                    "label": dict(zip(selection.values, selection.values, strict=True)),
                },
            }
            for selection in selections
        },
        "value": list(range(cell_count)),
    }

    def handle(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=dataset)

    client_type = httpx.Client
    transport = httpx.MockTransport(handle)

    def fake_client(*, timeout: httpx.Timeout) -> httpx.Client:
        return client_type(transport=transport, timeout=timeout)

    monkeypatch.setattr(httpx, "Client", fake_client)

    result = fetch_rest_dataset(config, corr_id="large-scb-post")

    assert result.ok and not result.cancelled
    assert result.corr_id == "large-scb-post"
    assert result.data is not None
    assert list(result.data.columns) == [selection.variable for selection in selections] + ["Value"]
    assert result.data.shape == (cell_count, 6)
    assert result.data["Value"].tolist() == list(range(cell_count))
    assert result.data["Region"].drop_duplicates().tolist() == list(codes)
    assert result.data["Tid"].drop_duplicates().tolist() == list(periods)
    assert result.data["Kon"].drop_duplicates().tolist() == ["1", "2"]
    assert len(captured) == 1
    assert captured[0].method == "POST"
    assert captured[0].url.query == b"lang=sv"
    assert json.loads(captured[0].content) == config.json_body


def test_fetch_rest_dataset_accumulates_page_number_payloads(monkeypatch):
    cfg = RestRequestConfig(
        name="Example",
        url="https://example.com",
        json_body=None,
        response_path="items",
        pagination=RestPaginationConfig(
            type="page_number",
            page_param="page",
            start_page=1,
            max_pages=3,
        ),
    )
    monkeypatch.setattr(
        "expo_jbm329.services.rest.rest_job.fetch_json_pages",
        lambda *args, **kwargs: (
            [
                {"items": [{"a": 1}]},
                {"items": [{"a": 2}]},
            ],
            0.2,
        ),
    )

    result = fetch_rest_dataset(cfg)

    assert result.ok is True
    assert result.data is not None
    assert result.data["a"].tolist() == [1, 2]


def test_rest_job_preserves_exact_values_across_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = RestRequestConfig(name="Example", url="https://example.com", response_path="items", json_body=None)
    monkeypatch.setattr(
        "expo_jbm329.services.rest.rest_job.fetch_json_pages",
        lambda *args, **kwargs: (
            [{"items": [{"value": 2**53 + 1, "flag": True}]}, {"items": [{"value": None, "flag": None}]}],
            0.2,
        ),
    )
    result = fetch_rest_dataset(cfg, corr_id="nullable-rest")
    assert result.ok and not result.cancelled
    assert result.corr_id == "nullable-rest"
    assert result.data.dtypes.astype(str).tolist() == ["Int64", "boolean"]
    assert result.data["value"].iloc[0] == 2**53 + 1


def test_rest_job_cancellation_during_normalization_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = RestRequestConfig(name="Example", url="https://example.com", json_body=None)
    monkeypatch.setattr(
        "expo_jbm329.services.rest.rest_job.fetch_json_pages",
        lambda *args, **kwargs: ([[{"value": 1}, {"value": None}]], 0.1),
    )
    checks = iter([False] * 5)
    result = fetch_rest_dataset(cfg, cancel_cb=lambda: next(checks, True), corr_id="cancel")
    assert result.cancelled and not result.ok
    assert result.data is None
    assert result.error is None
    assert result.corr_id == "cancel"


@pytest.mark.parametrize("payloads", [[], [{"missing": []}]])
def test_rest_job_normalization_errors_remain_explicit(monkeypatch: pytest.MonkeyPatch, payloads: list[object]) -> None:
    cfg = RestRequestConfig(name="Example", url="https://example.com", response_path="items", json_body=None)
    monkeypatch.setattr("expo_jbm329.services.rest.rest_job.fetch_json_pages", lambda *args, **kwargs: (payloads, 0.1))
    result = fetch_rest_dataset(cfg)
    assert not result.ok and not result.cancelled
    assert result.error
