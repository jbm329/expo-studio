from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from expo_jbm329.services.schema_cache import SchemaCacheEntry, SchemaCacheManager


class Recorder:
    def __init__(self) -> None:
        self.status: list[tuple[str, int | None]] = []
        self.progress: list[tuple[int, int]] = []
        self.autocomplete: list[str] = []

    def status_cb(self, text: str, timeout_ms: int | None = None) -> None:
        self.status.append((text, timeout_ms))

    def progress_cb(self, done: int, total: int) -> None:
        self.progress.append((done, total))

    def autocomplete_cb(self, conn_name: str) -> None:
        self.autocomplete.append(conn_name)


def make_manager() -> tuple[SchemaCacheManager, Recorder]:
    rec = Recorder()
    mgr = SchemaCacheManager(
        status_cb=rec.status_cb,
        progress_cb=rec.progress_cb,
        autocomplete_cb=rec.autocomplete_cb,
    )
    return mgr, rec


@pytest.mark.parametrize("outcome", ["result", "error"])
def test_stale_batch_callbacks_do_not_modify_reloaded_cache(monkeypatch, outcome):
    manager, recorder = make_manager()
    worker = MagicMock()
    runner = MagicMock(return_value=worker)
    manager.set_job_runner(runner)
    manager._cache["Duck"] = SchemaCacheEntry(tables=[{"schema": "main", "name": "old"}])
    token = manager._make_token("Duck")
    manager._run_next_batch("Duck", token, [("main", "old")], 1, 0, 1)
    callback = getattr(worker, outcome).connect.call_args.args[0]
    manager.clear_for("Duck")
    replacement = SchemaCacheEntry(tables=[{"schema": "main", "name": "new"}])
    manager._cache["Duck"] = replacement
    manager._make_token("Duck")
    callback({("main", "old"): [{"COLUMN_NAME": "stale"}]} if outcome == "result" else "old failure")
    assert replacement.columns == {}
    assert recorder.autocomplete == []
    assert recorder.progress == []
    assert recorder.status == []
    runner.assert_called_once()


def test_stale_bulk_error_does_not_launch_batch_for_new_configuration(monkeypatch):
    manager, recorder = make_manager()
    token = manager._make_token("Duck")
    manager.clear_for("Duck")
    manager._cache["Duck"] = SchemaCacheEntry(tables=[{"schema": "main", "name": "new"}])
    runner = MagicMock()
    manager.set_job_runner(runner)
    manager._make_token("Duck")
    manager._handle_bulk_error("Duck", token, "old failure")
    manager._run_next_batch("Duck", token, [], 1, 1, 1)
    manager._start_batch_prefetch("Duck", token)
    runner.assert_not_called()
    assert recorder.status == []
    assert recorder.progress == []
    assert recorder.autocomplete == []


def test_reload_settings_clamps_values() -> None:
    mgr, rec = make_manager()

    mgr.reload_settings({"schema_cache": {"prefetch_limit": -1, "prefetch_batch_size": 0, "ttl_seconds": 0}})

    assert any("updated" in msg.lower() for msg, _ in rec.status)


def test_warmup_tokens_are_unique_within_the_clock_resolution(monkeypatch):
    from expo_jbm329.services import schema_cache

    monkeypatch.setattr(schema_cache.time, "time", lambda: 1000.0)
    manager, _ = make_manager()

    first = manager._make_token("Duck")
    second = manager._make_token("Duck")

    assert first != second
    assert not manager._token_matches("Duck", first)


def test_batch_worker_stops_querying_after_disconnect(monkeypatch):
    from expo_jbm329.services import schema_cache

    manager, recorder = make_manager()
    manager._cache["Duck"] = SchemaCacheEntry()
    runner = MagicMock()
    manager.set_job_runner(runner)
    token = manager._make_token("Duck")
    queried: list[str] = []

    def list_columns(conn, schema, name, corr_id=None):
        queried.append(name)
        manager.clear_for(conn)  # The owner's teardown runs while the worker is busy.
        return [{"COLUMN_NAME": "id"}]

    monkeypatch.setattr(schema_cache, "list_columns", list_columns)
    manager._run_next_batch("Duck", token, [("main", "a"), ("main", "b"), ("main", "c")], 3, 0, 3)
    job, *job_args = runner.call_args.args[1:]

    partial_result = job(*job_args)

    assert queried == ["a"]
    assert partial_result == {("main", "a"): [{"COLUMN_NAME": "id"}]}
    assert runner.call_args.kwargs["connection_name"] == "Duck"
    runner.return_value.result.connect.call_args.args[0](partial_result)
    assert manager.get_cache_for("Duck") is None
    assert recorder.autocomplete == []


def test_bulk_worker_skips_query_after_disconnect(monkeypatch):
    from expo_jbm329.services import schema_cache

    manager, _ = make_manager()
    manager._cache["Duck"] = SchemaCacheEntry(tables=[{"schema": "main", "name": "a"}])
    runner = MagicMock()
    manager.set_job_runner(runner)
    bulk = MagicMock(return_value={})
    monkeypatch.setattr(schema_cache, "supports_bulk_column_listing", lambda conn: True)
    monkeypatch.setattr(schema_cache, "list_all_columns_map", bulk)
    manager.prefetch_columns_async("Duck")
    job, *job_args = runner.call_args.args[1:]

    manager.clear_for("Duck")

    assert job(*job_args) == {}
    bulk.assert_not_called()
    assert runner.call_args.kwargs["connection_name"] == "Duck"


def test_bulk_status_uses_db_errors_formatting_wrapper(monkeypatch):
    from expo_jbm329.services import schema_cache
    from expo_jbm329.utils.i18n_utils import translate_fmt

    mgr, rec = make_manager()
    mgr._cache["Conn1"] = SchemaCacheEntry(tables=[{"schema": "dbo", "name": "A"}])
    token = mgr._make_token("Conn1")
    formatter = MagicMock(wraps=translate_fmt)
    monkeypatch.setattr(schema_cache, "translate_fmt", formatter)
    mgr._on_bulk_done("Conn1", token, {("dbo", "A"): [{"COLUMN_NAME": "id"}]})

    formatter.assert_called_once_with("DbErrors", schema_cache.TR_AUTOCOMPLETE_READY_BULK, count="1")
    assert rec.status[-1] == (translate_fmt("DbErrors", schema_cache.TR_AUTOCOMPLETE_READY_BULK, count="1"), 8000)


def test_batch_status_uses_db_errors_formatting_wrapper(monkeypatch):
    from expo_jbm329.services import schema_cache
    from expo_jbm329.utils.i18n_utils import translate_fmt

    mgr, _ = make_manager()
    token = mgr._make_token("Conn1")
    formatter = MagicMock(wraps=translate_fmt)
    monkeypatch.setattr(schema_cache, "translate_fmt", formatter)
    runner = MagicMock()
    mgr.set_job_runner(runner)

    mgr._run_next_batch("Conn1", token, [("dbo", "A")], 1, 2, 3)

    formatter.assert_called_once_with("DbErrors", schema_cache.TR_PREPARING_AUTOCOMPLETE_BATCH, done="2", total="3")
    assert runner.call_args.kwargs["started_msg"] == translate_fmt(
        "DbErrors", schema_cache.TR_PREPARING_AUTOCOMPLETE_BATCH, done="2", total="3"
    )


def test_load_schema_uses_cache_and_status():
    mgr, rec = make_manager()
    mgr.reload_settings({"schema_cache": {"ttl_seconds": 300}})
    import expo_jbm329.services.schema_cache as sc

    sc.get_db_name = MagicMock(return_value="DB_Conn1")
    sc.list_tables = MagicMock(return_value=[{"schema": "dbo", "name": "A"}])
    sc.list_views = MagicMock(return_value=[{"schema": "dbo", "name": "V"}])

    entry = mgr.load_schema("Conn1", force_refresh=True)

    assert isinstance(entry, SchemaCacheEntry)
    assert rec.status[0][1] == 4000
    assert any(timeout == 0 for _, timeout in rec.status) is True
    assert mgr.is_cache_valid("Conn1") is True


def test_load_schema_returns_cached_entry_within_ttl():
    mgr, rec = make_manager()
    mgr.reload_settings({"schema_cache": {"ttl_seconds": 300}})
    import expo_jbm329.services.schema_cache as sc

    sc.get_db_name = MagicMock(return_value="DB_Conn1")
    sc.list_tables = MagicMock(return_value=[{"schema": "dbo", "name": "A"}])
    sc.list_views = MagicMock(return_value=[])

    first = mgr.load_schema("Conn1", force_refresh=True)
    rec.status.clear()
    second = mgr.load_schema("Conn1", force_refresh=False)

    assert first is second
    assert rec.status == []


def _patch_schema_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    import expo_jbm329.services.schema_cache as sc

    monkeypatch.setattr(sc, "get_db_name", MagicMock(return_value="DB_Conn1"))
    monkeypatch.setattr(sc, "list_tables", MagicMock(return_value=[{"schema": "dbo", "name": "A"}]))
    monkeypatch.setattr(sc, "list_views", MagicMock(return_value=None))


def test_fetch_schema_reads_without_touching_cache_or_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_schema_queries(monkeypatch)
    mgr, rec = make_manager()

    entry = mgr.fetch_schema("Conn1", corr_id="c1")

    assert entry.db_name == "DB_Conn1"
    assert entry.tables == [{"schema": "dbo", "name": "A"}]
    assert entry.views == []
    assert entry.columns == {}
    assert mgr.get_cache_for("Conn1") is None
    assert rec.status == []
    assert rec.autocomplete == []


def test_commit_schema_discards_stale_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_schema_queries(monkeypatch)
    mgr, rec = make_manager()
    previous = SchemaCacheEntry(db_name="old")
    mgr._cache["Conn1"] = previous
    entry = mgr.fetch_schema("Conn1")

    stored = mgr.commit_schema("Conn1", entry, is_current=lambda: False)

    assert stored is False
    assert mgr.get_cache_for("Conn1") is previous
    assert rec.status == []


def test_commit_schema_stores_current_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_schema_queries(monkeypatch)
    mgr, rec = make_manager()
    entry = mgr.fetch_schema("Conn1")

    stored = mgr.commit_schema("Conn1", entry, is_current=lambda: True)

    import expo_jbm329.services.schema_cache as sc

    assert stored is True
    assert mgr.get_cache_for("Conn1") is entry
    assert rec.status == [(sc.translate("DbErrors", sc.TR_SCHEMA_READY), 4000)]


def test_bulk_prefetch_falls_back_to_batch_when_bulk_empty(monkeypatch):
    mgr, rec = make_manager()
    mgr.reload_settings({"schema_cache": {"ttl_seconds": 300}})
    import expo_jbm329.services.schema_cache as sc

    monkeypatch.setattr(sc, "supports_bulk_column_listing", lambda conn: True)

    sc.get_db_name = MagicMock(return_value="DB_Conn1")
    sc.list_tables = MagicMock(return_value=[{"schema": "dbo", "name": "A"}])
    sc.list_views = MagicMock(return_value=[])
    sc.list_all_columns_map = MagicMock(return_value={})
    sc.list_columns = MagicMock(return_value=[{"COLUMN_NAME": "id", "DATA_TYPE": "int", "IS_NULLABLE": "NO"}])

    mgr.load_schema("Conn1", force_refresh=True)

    class Worker:
        def __init__(self):
            self.result = MagicMock(connect=lambda cb: cb({}))
            self.error = MagicMock(connect=lambda cb: None)

    mgr.set_job_runner(lambda *args, **kwargs: Worker())
    mgr.prefetch_columns_async("Conn1")

    assert rec.status


def test_batch_prefetch_updates_columns_when_no_runner():
    mgr, rec = make_manager()
    mgr.reload_settings({"schema_cache": {"ttl_seconds": 300}})
    import expo_jbm329.services.schema_cache as sc

    sc.get_db_name = MagicMock(return_value="DB_ConnX")
    sc.list_tables = MagicMock(return_value=[{"schema": "dbo", "name": "A"}])
    sc.list_views = MagicMock(return_value=[])
    sc.list_all_columns_map = MagicMock(return_value=None)
    sc.list_columns = MagicMock(return_value=[{"COLUMN_NAME": "id", "DATA_TYPE": "int", "IS_NULLABLE": "NO"}])

    mgr.load_schema("ConnX", force_refresh=True)
    mgr.prefetch_columns_async("ConnX")

    assert rec.progress


def test_prefetch_skips_bulk_job_when_dialect_does_not_support_it(monkeypatch):
    mgr, rec = make_manager()
    mgr.reload_settings({"schema_cache": {"ttl_seconds": 300}})
    import expo_jbm329.services.schema_cache as sc

    monkeypatch.setattr(sc, "get_db_name", MagicMock(return_value="main"))
    monkeypatch.setattr(sc, "list_tables", MagicMock(return_value=[{"schema": "main", "name": "A"}]))
    monkeypatch.setattr(sc, "list_views", MagicMock(return_value=[]))
    bulk = MagicMock(side_effect=AssertionError("bulk must not run"))
    monkeypatch.setattr(sc, "list_all_columns_map", bulk)
    monkeypatch.setattr(sc, "supports_bulk_column_listing", lambda conn: False)
    monkeypatch.setattr(
        sc, "list_columns", MagicMock(return_value=[{"COLUMN_NAME": "id", "DATA_TYPE": "int", "IS_NULLABLE": "NO"}])
    )

    mgr.load_schema("Lite", force_refresh=True)
    rec.status.clear()

    submitted = []

    class Worker:
        def __init__(self, payload):
            self.result = MagicMock(connect=lambda cb: cb(payload))
            self.error = MagicMock(connect=lambda cb: None)

    def runner(_parent, fn, *args, **kwargs):
        submitted.append(fn)
        return Worker(fn(*args))

    mgr.set_job_runner(runner)
    mgr.prefetch_columns_async("Lite")

    bulk.assert_not_called()
    assert submitted
    assert all(fn.__name__ == "batch_job" for fn in submitted)
    assert mgr.get_cache_for("Lite").columns[("main", "A")][0]["COLUMN_NAME"] == "id"
    assert not any("batch" in msg.lower() and "fail" in msg.lower() for msg, _ in rec.status)
