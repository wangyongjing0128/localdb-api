import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DELETION_RATIO_SQL = yaml.safe_load((ROOT / "config/example.yaml").read_text())[
    "queries"
][0]["sql"]


def write_queries_config(
    database: Path, config_path: Path, queries: list[dict[str, str]]
) -> None:
    config_path.write_text(
        yaml.safe_dump({"database": {"path": str(database)}, "queries": queries})
    )


def write_config(database: Path, config_path: Path, sql: str = DELETION_RATIO_SQL) -> None:
    write_queries_config(
        database,
        config_path,
        [{"id": "invoice-deletion-ratio", "sql": sql}],
    )


def assert_startup_rejected(config_path: Path) -> str:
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
        output, _ = process.communicate(timeout=3)
    except subprocess.TimeoutExpired as error:
        process.kill()
        output, _ = process.communicate()
        raise AssertionError(
            f"Service started instead of rejecting invalid configuration:\n{output}"
        ) from error

    assert process.returncode != 0, output
    return output


def test_missing_source_database_is_rejected_at_startup(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(tmp_path / "missing.db", config_path)

    assert_startup_rejected(config_path)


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

    assert_startup_rejected(config_path)


def test_empty_sql_is_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    sqlite3.connect(database).close()
    write_config(database, config_path, sql="  \n  ")

    assert_startup_rejected(config_path)


def test_multiple_sql_statements_are_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    sqlite3.connect(database).close()
    write_config(database, config_path, sql="SELECT 1; SELECT 2")

    assert_startup_rejected(config_path)


def test_write_sql_is_rejected_at_startup(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE invoice (gross_amount TEXT)")
    write_config(database, config_path, sql="DELETE FROM invoice")

    assert_startup_rejected(config_path)
