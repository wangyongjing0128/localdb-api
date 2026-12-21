import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
INVOICE_DELETION_RATIO_SQL = yaml.safe_load((ROOT / "config/example.yaml").read_text())[
    "queries"
][0]["sql"]


def write_queries_config(
    database: Path, config_path: Path, queries: list[dict[str, str]]
) -> None:
    config_path.write_text(
        yaml.safe_dump({"database": {"path": str(database)}, "queries": queries})
    )


def write_config(
    database: Path, config_path: Path, sql: str = INVOICE_DELETION_RATIO_SQL
) -> None:
    write_queries_config(
        database,
        config_path,
        [{"id": "invoice-deletion-ratio", "sql": sql}],
    )


def assert_startup_rejected(config_path: Path, *, timeout: float = 3) -> str:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "localdb_api",
            "--config",
            str(config_path),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
        ],
        cwd=ROOT,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        process.kill()
        output, _ = process.communicate()
        raise AssertionError(
            f"Service did not reject configuration within {timeout} seconds:\n{output}"
        ) from error

    assert process.returncode != 0, output
    return output


def test_missing_source_database_is_rejected_at_startup(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(tmp_path / "missing.db", config_path)

    output = assert_startup_rejected(config_path)

    assert "missing.db" in output


def test_duplicate_published_query_ids_are_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    sqlite3.connect(database).close()
    write_queries_config(
        database,
        config_path,
        [
            {"id": "duplicate", "sql": "SELECT 1"},
            {"id": "duplicate", "sql": "SELECT 2"},
        ],
    )

    output = assert_startup_rejected(config_path)

    assert "unique" in output


def test_empty_sql_is_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    sqlite3.connect(database).close()
    write_config(database, config_path, sql="  \n  ")

    output = assert_startup_rejected(config_path)

    assert "must not be empty" in output


def test_multiple_sql_statements_are_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    sqlite3.connect(database).close()
    write_config(database, config_path, sql="SELECT 1; SELECT 2")

    output = assert_startup_rejected(config_path)

    assert "invoice-deletion-ratio" in output


def test_write_sql_is_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE invoice (gross_amount TEXT)")
    write_config(database, config_path, sql="DELETE FROM invoice")

    output = assert_startup_rejected(config_path)

    assert "invoice-deletion-ratio" in output


def test_sql_invalid_in_the_execution_contract_is_rejected_at_startup(
    tmp_path: Path,
) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE invoice (gross_amount TEXT)")
    write_config(database, config_path, sql="SELECT 1; -- trailing comment")

    output = assert_startup_rejected(config_path)

    assert "invoice-deletion-ratio" in output


def test_non_sqlite_source_database_is_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    database.write_bytes(b"not a SQLite database")
    write_config(database, config_path, sql="SELECT 1")

    output = assert_startup_rejected(config_path)

    assert "not a database" in output


def test_startup_database_probe_uses_the_configured_query_timeout(
    tmp_path: Path,
) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE invoice (gross_amount TEXT)")
    config_path.write_text(
        yaml.safe_dump(
            {
                "database": {"path": str(database)},
                "queries": [{"id": "fixed-ratio", "sql": "SELECT 1"}],
                "runtime": {"query_timeout_seconds": 0.1},
            }
        )
    )

    blocker = sqlite3.connect(database)
    try:
        blocker.execute("BEGIN EXCLUSIVE")
        output = assert_startup_rejected(config_path, timeout=1)
    finally:
        blocker.close()

    assert "database is locked" in output


@pytest.mark.parametrize(
    "runtime",
    [
        {"cache_ttl_seconds": -1},
        {"rate_limit_requests": 0},
        {"rate_limit_window_seconds": 0},
        {"max_concurrent_queries": 0},
        {"query_timeout_seconds": 0},
        {"query_timeout_seconds": float("inf")},
        {"cache_ttl_seconds": float("nan")},
        {"cache_ttl_seconds": 60, "unknown_setting": 1},
    ],
)
def test_unsafe_runtime_settings_are_rejected_at_startup(
    tmp_path: Path, runtime: dict[str, object]
) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    sqlite3.connect(database).close()
    config_path.write_text(
        yaml.safe_dump(
            {
                "database": {"path": str(database)},
                "queries": [{"id": "fixed-ratio", "sql": "SELECT 1"}],
                "runtime": runtime,
            }
        )
    )

    output = assert_startup_rejected(config_path)

    assert "runtime" in output
