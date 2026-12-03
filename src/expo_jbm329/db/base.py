"""Database API Facade.

This module provides the *public, high-level database API* for the rest of the
application.

It serves as an enterprise-style **facade** on top of:

    * Connection configuration & normalization
    * Dependency injection (drivers + dialects)
    * DbService (query execution, error classification, dialect integration)
    * Metadata helpers (tables/views/columns/etc.)
    * High-level SELECT builders (SELECT *, auto column list, TOP/LIMIT)

All UI/controllers should call THIS module, not the lower-level layers.

Architecture layering:
    workbench/*         -> db/base.py (this facade)
                        -> DbService (execution)
                        -> Dialects (SQL syntax rules)
                        -> Drivers (ODBC/pymysql/sqlite etc.)
"""

from __future__ import annotations

import contextlib
import logging
import threading
from functools import partial
from typing import TYPE_CHECKING, cast

from expo_jbm329.app.settings.config_store import read_connections
from expo_jbm329.db.core.di import ServiceRegistry
from expo_jbm329.db.core.errors import (
    TR_CONNECTION_NOT_OPEN,
    TR_CONNECTION_NOT_OPEN_HINT,
    TR_COULD_NOT_INIT_CONN,
    TR_INVALID_CONFIG_DUCKDB,
    TR_INVALID_CONFIG_HINT_DUCKDB,
    ConnectionNotOpenError,
    classify_duckdb,
)
from expo_jbm329.db.core.models import ConnectionConfig, EngineKey, ProtocolKey, SqlError, SqlResult, TimeoutConfig
from expo_jbm329.db.dialects.ansi import AnsiDialect
from expo_jbm329.db.dialects.duckdb import DuckDbDialect
from expo_jbm329.db.dialects.mssql import MssqlDialect
from expo_jbm329.db.dialects.mysql import MySqlDialect
from expo_jbm329.db.dialects.postgres import PostgresDialect
from expo_jbm329.db.dialects.sqlite import SqliteDialect
from expo_jbm329.db.drivers.sa_duckdb import SqlAlchemyDuckDbDriver
from expo_jbm329.db.drivers.sa_mysql import SqlAlchemyMySqlDriver
from expo_jbm329.db.drivers.sa_odbc import SqlAlchemyOdbcDriver
from expo_jbm329.db.drivers.sa_postgres import SqlAlchemyPostgresDriver
from expo_jbm329.db.drivers.sa_sqlite import SqlAlchemySqliteDriver
from expo_jbm329.db.service import DbService

if TYPE_CHECKING:
    from collections.abc import Callable

    import pandas as pd

    from expo_jbm329.db.core.interfaces import DialectProtocol
    from expo_jbm329.db.core.object_properties import ObjectProperties, SchemaObjectIdentity

logger = logging.getLogger("applogger.db")

# =============================================================================
# Dependency Injection: Driver + Dialect Registry
# =============================================================================

_registry = ServiceRegistry()

# Drivers
_registry.register_driver("odbc", SqlAlchemyOdbcDriver)
_registry.register_driver("psycopg", partial(SqlAlchemyPostgresDriver, "psycopg"))
_registry.register_driver("pymysql", partial(SqlAlchemyMySqlDriver, "pymysql"))
_registry.register_driver("mysqlconnector", partial(SqlAlchemyMySqlDriver, "mysqlconnector"))
_registry.register_driver("sqlite", SqlAlchemySqliteDriver)
_registry.register_driver("duckdb", SqlAlchemyDuckDbDriver)

# Dialects
_registry.register_dialect("postgresql", PostgresDialect)
_registry.register_dialect("postgres", PostgresDialect)
_registry.register_dialect("mysql", MySqlDialect)
_registry.register_dialect("mariadb", MySqlDialect)
_registry.register_dialect("mssql", MssqlDialect)
_registry.register_dialect("sqlite", SqliteDialect)
_registry.register_dialect("duckdb", DuckDbDialect)

# =============================================================================
# Global Service Cache (per connection)
# =============================================================================

_services: dict[str, tuple[DbService, ConnectionConfig]] = {}
_services_lock = threading.Lock()
_connection_guard: Callable[[str], bool] | None = None
_login_timeout_s: int | None = 10
_query_timeout_s: int | None = 30


# =============================================================================
# Timeout Configuration
# =============================================================================


def configure_timeouts(*, login_timeout_s: int | None = None, query_timeout_s: int | None = None) -> None:
    """Configure global default timeouts for newly created DbService instances.

    Args:
        login_timeout_s: Max seconds to wait for establishing a database connection.
        query_timeout_s: Max seconds for individual query execution (driver dependent).

    Raises:
        ValueError: If either timeout value is negative.
    """
    global _login_timeout_s, _query_timeout_s  # noqa: PLW0603 - process-wide DB timeout defaults.

    if login_timeout_s is not None:
        if login_timeout_s < 0:
            msg = "login_timeout_s cannot be negative."
            raise ValueError(msg)
        _login_timeout_s = int(login_timeout_s)

    if query_timeout_s is not None:
        if query_timeout_s < 0:
            msg = "query_timeout_s cannot be negative."
            raise ValueError(msg)
        _query_timeout_s = int(query_timeout_s)

    logger.debug("DB timeouts configured: login=%s, query=%s", _login_timeout_s, _query_timeout_s)


# =============================================================================
# ConnectionConfig Builder
# =============================================================================


def validate_duckdb_connection(
    database: str | None,
    *,
    protocol: str = "duckdb",
    extra: dict[str, object] | None = None,
) -> SqlError | None:
    """Validate DuckDB form settings without opening or creating a database.

    Args:
        database: Existing local database file path.
        protocol: Selected protocol, which must be DuckDB.
        extra: Extra options, which must be empty for read-only file connections.

    Returns:
        A translatable error descriptor for invalid settings, otherwise None.
    """
    if protocol != "duckdb":
        return SqlError("connection", None, TR_INVALID_CONFIG_DUCKDB, TR_INVALID_CONFIG_HINT_DUCKDB)
    cfg = ConnectionConfig(name="validation", engine="duckdb", protocol="duckdb", database=database, extra=extra)
    try:
        SqlAlchemyDuckDbDriver().validate_configuration(cfg)
    except (OSError, ValueError) as exc:
        logger.warning("Invalid DuckDB connection settings: %s", exc)
        return classify_duckdb(exc)
    return None


def _normalize_engine_key(raw_engine: object) -> EngineKey:
    """Normalize a configured ``db_type`` value to an engine key.

    Unknown or missing values map to "mssql" to preserve existing behavior.

    Args:
        raw_engine: The raw ``db_type`` value from the connection config.

    Returns:
        The normalized engine key.
    """
    engine = raw_engine.lower() if isinstance(raw_engine, str) and raw_engine else "mssql"
    match engine:
        case "postgres" | "postgresql":
            return "postgresql"
        case "mysql":
            return "mysql"
        case "mariadb":
            return "mariadb"
        case "sqlite":
            return "sqlite"
        case "duckdb":
            return "duckdb"
        case "oracle":
            return "oracle"
        case _:
            return "mssql"


def _build_connection_config(connection_name: str) -> ConnectionConfig:
    """Construct a ConnectionConfig from user configuration.

    Responsibilities:
        * Normalize engine names (mssql/mysql/mariadb/sqlite/postgresql/oracle/duckdb).
        * Determine protocol (odbc/pymysql/sqlite/mysqlconnector/duckdb).
        * Build ODBC connection string *only* when protocol == 'odbc'.
        * Keep discrete fields for all non-ODBC drivers.
        * SQLite: treat "database" as file path or ':memory:'; no ODBC used.
        * DuckDB: require an existing file and enforce read-only access in its driver.

    Args:
        connection_name: The name of the connection to build.

    Returns:
        A fully normalized configuration object used by DbService and drivers.

    Raises:
        RuntimeError: If the configuration for the connection is missing.
    """
    conns = read_connections()
    rec = conns.get(connection_name)
    if not isinstance(rec, dict):
        msg = f"Missing config for '{connection_name}'"
        raise TypeError(msg)

    # --- Engine normalization -------------------------------------------------
    engine_key = _normalize_engine_key(rec.get("db_type"))

    # --- Protocol selection ---------------------------------------------------
    raw_protocol = rec.get("protocol")
    if isinstance(raw_protocol, str) and raw_protocol:
        protocol = raw_protocol.lower()
        if protocol == "psycopg2":
            protocol = "psycopg"
    elif engine_key == "sqlite":
        protocol = "sqlite"
    elif engine_key == "duckdb":
        protocol = "duckdb"
    elif engine_key == "postgresql":
        protocol = "psycopg"
    else:
        protocol = "odbc"

    if (engine_key == "duckdb" or protocol == "duckdb") and not (engine_key == "duckdb" and protocol == "duckdb"):
        raise ValueError(TR_INVALID_CONFIG_DUCKDB)

    # --- Common fields --------------------------------------------------------
    raw_server = rec.get("server", "")
    server = raw_server if isinstance(raw_server, str) else ""
    port_raw = rec.get("port", None)
    try:
        port = int(cast("str | int", port_raw)) if port_raw not in (None, "") else None
    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        port = None

    def _optional_str(value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    database = _optional_str(rec.get("database"))
    user = _optional_str(rec.get("user"))
    password = _optional_str(rec.get("password"))
    dsn = _optional_str(rec.get("dsn"))
    raw_extra = rec.get("extra")
    extra = raw_extra if isinstance(raw_extra, dict) else {}

    # --- Protocol-specific connection string handling ------------------------
    odbc_connect = None

    if protocol == "odbc":
        # Build an ODBC connection string (e.g., for SQL Server)
        raw_driver = rec.get("driver", "")
        driver = raw_driver if isinstance(raw_driver, str) else ""
        if driver and not (driver.startswith("{") and driver.endswith("}")):
            driver = "{" + driver + "}"

        odbc_server = server
        if port is not None:
            with contextlib.suppress(Exception):
                odbc_server = f"{server},{int(port)}"

        parts = []
        if driver:
            parts.append(f"Driver={driver};")
        if odbc_server:
            parts.append(f"Server={odbc_server};")
        if database:
            parts.append(f"Database={database};")

        tc = str(rec.get("trusted_connection", "")).lower().strip()
        if tc in ("yes", "true", "1", "y"):
            parts.append("Trusted_Connection=yes;")
        else:
            if user:
                parts.append(f"UID={user};")
            if password:
                parts.append(f"PWD={password};")

        candidate = "".join(parts)
        odbc_connect = candidate or _optional_str(rec.get("odbc_connect"))

    elif protocol == "sqlite":
        # SQLite uses no ODBC. database is filepath or ':memory:'.
        if not database:
            fp = _optional_str(rec.get("filepath")) or _optional_str(rec.get("path"))
            if fp:
                database = fp

    else:
        # Non-ODBC protocols: leave odbc_connect=None
        pass

    return ConnectionConfig(
        name=connection_name,
        engine=engine_key,
        protocol=cast("ProtocolKey", protocol),
        database=database,
        server=server,
        port=port,
        user=user,
        password=password,
        odbc_connect=odbc_connect,
        dsn=dsn,
        extra=cast("dict[str, object]", extra),
    )


# =============================================================================
# DbService Factory & Lifetime Management
# =============================================================================


def _create_service_with_config(connection_name: str) -> tuple[DbService, ConnectionConfig]:
    """Create an uncached DbService and its config without opening a connection.

    Args:
        connection_name: The name of the connection.

    Returns:
        A tuple of (DbService, ConnectionConfig).
    """
    cfg = _build_connection_config(connection_name)
    driver = _registry.create_driver(cfg.protocol)
    dialect = _registry.create_dialect(cfg.engine)
    svc = DbService(
        driver=driver,
        dialect=dialect,
        timeouts=TimeoutConfig(_login_timeout_s, _query_timeout_s),
        allow_exec=True,
    )
    return svc, cfg


def set_connection_guard(is_open: Callable[[str], bool] | None) -> None:
    """Allow cached backends only for connections the guard reports as open.

    The application installs the connection owner's query so that late work
    for a disconnected connection fails instead of silently reconnecting.
    Without a guard every configured connection may open a backend.

    The guard is called while holding the backend cache lock, so it must not
    call back into this module. Holding the lock means a backend created just
    before a disconnect is always seen, and closed, by that disconnect.

    Args:
        is_open: Returns whether a connection may open a backend, or ``None``
            to remove the guard.
    """
    global _connection_guard  # noqa: PLW0603 - module-level facade configuration
    _connection_guard = is_open


def _get_service_with_config(connection_name: str) -> tuple[DbService, ConnectionConfig]:
    """Retrieve (or create) a DbService instance and its config.

    Ensures:
        * Driver and dialect resolved via DI.
        * Timeout configuration applied.
        * Per-connection service and config cached for reuse.

    Args:
        connection_name: The name of the connection.

    Returns:
        A tuple of (DbService, ConnectionConfig).

    Raises:
        ConnectionNotOpenError: If the connection guard reports the connection as not open.
    """
    # UI actions and schema workers may ask for the same connection at once;
    # creating outside the lock could cache one service and orphan the other.
    # Creating a service only builds objects and never opens a connection.
    with _services_lock:
        guard = _connection_guard
        if guard is not None and not guard(connection_name):
            raise ConnectionNotOpenError(connection_name)
        entry = _services.get(connection_name)
        if entry is None:
            entry = _create_service_with_config(connection_name)
            _services[connection_name] = entry

    return entry


def close_connection(connection_name: str) -> None:
    """Dispose the DbService and cached engine(s) for one connection.

    The service is removed from the cache under the lock and disposed outside
    it, so a slow driver shutdown never blocks other connections. Workers that
    still hold the disposed service get `BackendDisposedError` instead of a
    new connection pool.

    Args:
        connection_name: The name of the connection to close.
    """
    with _services_lock:
        entry = _services.pop(connection_name, None)
    if entry is not None:
        svc, _ = entry
        svc.dispose()


def close_all_connections() -> None:
    """Dispose all active DbService instances across all connections.

    Intended for application shutdown.
    """
    with _services_lock:
        entries = list(_services.values())
        _services.clear()
    for svc, _ in entries:
        svc.dispose()


def get_dialect(connection_name: str) -> DialectProtocol:
    """Return the SQL dialect for a connection without opening a connection.

    Reuses the dialect of an already created DbService when available;
    otherwise resolves it from the connection configuration. Falls back to
    AnsiDialect when the configuration is missing or the engine has no
    registered dialect.

    Args:
        connection_name: The name of the connection.

    Returns:
        The dialect used to format SQL for the connection.
    """
    with _services_lock:
        entry = _services.get(connection_name)
    if entry is not None:
        return entry[0].dialect

    try:
        record = read_connections().get(connection_name)
    except OSError:
        logger.debug("get_dialect: failed to read connections, using ANSI fallback (conn=%s)", connection_name)
        return AnsiDialect()

    if not isinstance(record, dict):
        logger.debug("get_dialect: no config for connection, using ANSI fallback (conn=%s)", connection_name)
        return AnsiDialect()

    engine_key = _normalize_engine_key(record.get("db_type"))
    try:
        return _registry.create_dialect(engine_key)
    except KeyError:
        # Oracle / unknown engines can be configured but have no engine-specific dialect yet.
        logger.debug(
            "get_dialect: no dialect registered, using ANSI fallback (conn=%s, engine=%s)",
            connection_name,
            engine_key,
        )
        return AnsiDialect()


# =============================================================================
# Public Execution API
# =============================================================================


_SERVICE_INIT_ERRORS = (
    AttributeError,
    ConnectionError,
    FileNotFoundError,
    IndexError,
    KeyError,
    LookupError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
)


def _service_init_failure(connection_name: str, error: Exception) -> SqlResult:
    """Log and describe a failure to set up a database service.

    Args:
        connection_name: The name of the connection.
        error: The exception raised while setting up or using the service.

    Returns:
        Failed result with a connection error category.
    """
    logger.error(
        "Failed to initialize database service for '%s'",
        connection_name,
        exc_info=error,
    )
    return SqlResult(
        ok=False,
        cancelled=False,
        error=SqlError(
            category="connection",
            code=None,
            message=TR_COULD_NOT_INIT_CONN,
            hint=str(error),
        ),
    )


def execute_sql_safe(
    connection_name: str,
    sql_text: str,
    top_n: int | None = None,
    corr_id: str | None = None,
    cancel_cb: Callable[[], bool] | None = None,
    job_id: str | None = None,
) -> SqlResult:
    """Execute a SQL statement and return a SqlResult.

    Args:
        connection_name: Logical connection identifier from user configuration.
        sql_text: Raw SQL text to execute.
        top_n: Optional number of rows to limit (server- or client-side).
        corr_id: Optional correlation ID for logging.
        cancel_cb: Optional cooperative cancellation callback.
        job_id: Optional execution/job identifier.

    Returns:
        Structured, UI-safe result with data frame, metadata, and error object.
    """
    try:
        if cancel_cb is not None and cancel_cb():
            return SqlResult(
                ok=False,
                cancelled=True,
            )

        svc, cfg = _get_service_with_config(connection_name)

        return svc.execute_sql(
            cfg,
            sql_text,
            top_n=top_n,
            corr_id=corr_id,
            cancel_cb=cancel_cb,
            job_id=job_id,
        )

    except ConnectionNotOpenError:
        logger.warning("Refused to run SQL for '%s': the connection is not connected", connection_name)
        return SqlResult(
            ok=False,
            cancelled=False,
            error=SqlError(
                category="connection",
                code=None,
                message=TR_CONNECTION_NOT_OPEN,
                hint=TR_CONNECTION_NOT_OPEN_HINT,
            ),
        )
    except _SERVICE_INIT_ERRORS as e:
        return _service_init_failure(connection_name, e)


def probe_connection(connection_name: str, sql_text: str, *, corr_id: str | None = None) -> SqlResult:
    """Run a probe statement through a temporary backend that is never cached.

    Testing a connection must not leave a backend open behind the connection
    owner's back, so the probe uses its own service and always disposes it.
    A connection that is open in the schema browser keeps its own backend.
    The probe is allowed for disconnected connections and ignores the
    connection guard.

    Args:
        connection_name: Logical connection identifier from user configuration.
        sql_text: Probe statement to execute, such as ``SELECT 1``.
        corr_id: Optional correlation ID for logging.

    Returns:
        Structured, UI-safe result with metadata and error object.
    """
    try:
        svc, cfg = _create_service_with_config(connection_name)
    except _SERVICE_INIT_ERRORS as e:
        return _service_init_failure(connection_name, e)

    try:
        return svc.execute_sql(cfg, sql_text, corr_id=corr_id)
    except _SERVICE_INIT_ERRORS as e:
        return _service_init_failure(connection_name, e)
    finally:
        svc.dispose()


def fetch_df(connection_name: str, sql: str) -> pd.DataFrame | None:
    """Convenience wrapper returning only the DataFrame part of a query result.

    Prefer using execute_sql_safe() for full error and detail control.

    Args:
        connection_name: The name of the connection.
        sql: The SQL query string.

    Returns:
        A pandas DataFrame if the query was successful, otherwise None.
    """
    res = execute_sql_safe(connection_name, sql, top_n=None)
    return res.data if res.ok else None


# =============================================================================
# Public Metadata API (Facade over DbService)
# =============================================================================


def get_object_properties(
    connection_name: str,
    identity: SchemaObjectIdentity,
    *,
    corr_id: str | None = None,
) -> ObjectProperties:
    """Retrieve read-only catalog properties using the connection's service.

    Args:
        connection_name: Saved connection owning the inspected object.
        identity: Unquoted schema object identity.
        corr_id: Optional correlation ID for logging.

    Returns:
        The object's typed metadata snapshot.

    Raises:
        ObjectPropertiesNotSupportedError: The engine has no implemented provider.
    """
    svc, cfg = _get_service_with_config(connection_name)
    return svc.get_object_properties(cfg, identity, corr_id=corr_id)


def list_tables(connection_name: str, corr_id: str | None = None) -> list[dict[str, str]]:
    """List all tables for the given connection.

    Args:
        connection_name: The name of the connection.
        corr_id: Optional correlation ID for logging.

    Returns:
        A list of dictionaries with table metadata (schema, name).
    """
    svc, cfg = _get_service_with_config(connection_name)
    return svc.list_tables(cfg, corr_id=corr_id)


def list_views(connection_name: str, corr_id: str | None = None) -> list[dict[str, str]]:
    """List all views for the given connection.

    Args:
        connection_name: The name of the connection.
        corr_id: Optional correlation ID for logging.

    Returns:
        A list of dictionaries with view metadata (schema, name).
    """
    svc, cfg = _get_service_with_config(connection_name)
    return svc.list_views(cfg, corr_id=corr_id)


def list_columns(
    connection_name: str, schema: str, object_name: str, corr_id: str | None = None
) -> list[dict[str, str]]:
    """List all columns for a specific table or view.

    Args:
        connection_name: The name of the connection.
        schema: The schema name.
        object_name: The object name.
        corr_id: Optional correlation ID for logging.

    Returns:
        A list of dictionaries with column metadata.
    """
    svc, cfg = _get_service_with_config(connection_name)
    return svc.list_columns(cfg, schema, object_name, corr_id=corr_id)


# =============================================================================
# High-Level Builders & Extended Metadata (Dialect-aware)
# =============================================================================


def get_db_name(connection_name: str, corr_id: str | None = None) -> str:
    """Return the database name for the connection using dialect-aware rules.

    MSSQL uses DB_NAME(); others return the configured database or connection name.

    Args:
        connection_name: The name of the connection.
        corr_id: Optional correlation ID for logging.

    Returns:
        The database name.
    """
    try:
        svc, cfg = _get_service_with_config(connection_name)
        return svc.get_db_name(cfg, corr_id=corr_id)
    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        # Fallback if initialization fails
        return connection_name


def build_select_star(
    connection_name: str, schema: str, object_name: str, *, top_n: int | None = None, corr_id: str | None = None
) -> str:
    """Build a SELECT * query with dialect quoting and optional TOP/LIMIT.

    Args:
        connection_name: The name of the connection.
        schema: The schema name.
        object_name: The object name.
        top_n: Optional number of rows to limit.
        corr_id: Optional correlation ID for logging.

    Returns:
        The generated SQL text.
    """
    try:
        svc, _ = _get_service_with_config(connection_name)
        return svc.build_select_star(schema, object_name, top_n=top_n, corr_id=corr_id)
    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        # Fallback quoting if service initialization fails
        qtable = get_dialect(connection_name).qualify(schema, object_name)
        return f"SELECT * FROM {qtable}"  # noqa: S608 - identifiers are quoted by the dialect


def build_select_distinct(
    connection_name: str,
    schema: str,
    object_name: str,
    column_name: str,
    corr_id: str | None = None,
) -> str:
    """Build a SELECT DISTINCT query with dialect-aware quoting."""
    _ = corr_id  # For future logging or tracing
    try:
        svc, _ = _get_service_with_config(connection_name)
        return svc.build_select_distinct(schema, object_name, column_name)
    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        # Fallback quoting if service initialization fails
        dialect = get_dialect(connection_name)
        qcolumn = dialect.quote_ident(column_name)
        qtable = dialect.qualify(schema, object_name)
        return f"SELECT DISTINCT {qcolumn}\nFROM {qtable}"


def build_select_columns_auto(
    connection_name: str,
    schema: str,
    object_name: str,
    *,
    top_n: int | None = None,
    with_schema: bool = False,
    corr_id: str | None = None,
) -> str:
    """Auto-generate a SELECT statement listing all columns for the object.

    Falls back to SELECT * when metadata is unavailable.

    Args:
        connection_name: The name of the connection.
        schema: The schema name.
        object_name: The object name.
        top_n: Optional number of rows to limit.
        with_schema: Whether to prefix column names with the schema name.
        corr_id: Optional correlation ID for logging and tracing.

    Returns:
        The generated SQL text.
    """
    try:
        svc, cfg = _get_service_with_config(connection_name)
        return svc.build_select_columns_auto(
            conn=cfg,
            schema=schema,
            object_name=object_name,
            top_n=top_n,
            with_schema=with_schema,
            corr_id=corr_id,
        )
    except (
        AttributeError,
        ConnectionError,
        FileNotFoundError,
        IndexError,
        KeyError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        return build_select_star(connection_name, schema, object_name, top_n=top_n, corr_id=corr_id)


def supports_bulk_column_listing(connection_name: str) -> bool:
    """Return whether the connection's dialect can list all columns in one query.

    Resolves the dialect without opening a database connection, so callers can
    choose between bulk and per-table column loading up front.

    Args:
        connection_name: The name of the connection.

    Returns:
        True if the dialect provides a whole-database column query.
    """
    return bool(get_dialect(connection_name).sql_all_columns())


def list_all_columns_map(
    connection_name: str, corr_id: str | None = None
) -> dict[tuple[str, str], list[dict[str, str]]]:
    """Return a mapping of (schema, table) to lists of column metadata.

    If the dialect does not support whole-database listing, raises
    BulkColumnListingNotSupportedError (an AttributeError), allowing callers to
    fall back to per-table batch loading. Use supports_bulk_column_listing()
    to check up front.

    Args:
        connection_name: The name of the connection.
        corr_id: Optional correlation ID for logging and tracing.

    Returns:
        A mapping from (schema, table) tuples to lists of column metadata.

    Raises:
        BulkColumnListingNotSupportedError: If the dialect does not support bulk column listing.
    """
    svc, cfg = _get_service_with_config(connection_name)
    return svc.list_all_columns_map(cfg, corr_id=corr_id)
