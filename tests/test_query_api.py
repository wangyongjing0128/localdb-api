import hashlib
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
DELETION_RATIO_SQL = (ROOT / "tests/fixtures/invoice_deletion_ratio.sql").read_text()


def current_utc_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def create_invoice_database(
    path: Path, valid_amounts: list[float], deleted_amounts: list[float]
) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE invoice (gross_amount TEXT, report_date TEXT)")
        connection.execute("CREATE TABLE invoice2 (gross_amount TEXT, report_date TEXT)")
        report_date = f"{current_utc_month()}-15"
        connection.executemany(
            "INSERT INTO invoice VALUES (?, ?)",
            [(str(amount), report_date) for amount in valid_amounts],
        )
        connection.executemany(
            "INSERT INTO invoice2 VALUES (?, ?)",
            [(str(amount), report_date) for amount in deleted_amounts],
        )


def write_config(
    database: Path,
    config_path: Path,
    additional_queries: list[dict[str, str]] | None = None,
) -> None:
    queries = [{"id": "invoice-deletion-ratio", "sql": DELETION_RATIO_SQL}]
    queries.extend(additional_queries or [])
    config_path.write_text(
        yaml.safe_dump({"database": {"path": str(database)}, "queries": queries})
    )


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def running_service(config_path: Path) -> Iterator[str]:
    port = available_port()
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
            str(port),
        ],
        cwd=ROOT,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(base_url=base_url, trust_env=False) as client:
            deadline = time.monotonic() + 10
            while True:
                if process.poll() is not None:
                    output = process.stdout.read() if process.stdout else ""
                    raise RuntimeError(f"Service exited during startup:\n{output}")
                try:
                    if client.get("/healthz", timeout=0.2).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("Service did not become healthy within 10 seconds")
                time.sleep(0.05)
        yield base_url
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def test_invoice_deletion_ratio_is_published(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(database, config_path)

    with running_service(config_path) as base_url, httpx.Client(
        base_url=base_url, trust_env=False
    ) as client:
        response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert response.status_code == 200
    assert response.json() == {
        "value": 25.0,
        "unit": "percent",
        "period": current_utc_month(),
    }


def test_zero_denominator_returns_zero(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(database, config_path)

    with running_service(config_path) as base_url, httpx.Client(
        base_url=base_url, trust_env=False
    ) as client:
        response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert response.status_code == 200
    assert response.json() == {
        "value": 0.0,
        "unit": "percent",
        "period": current_utc_month(),
    }


def test_multiple_published_queries_are_independently_available(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(
        database,
        config_path,
        additional_queries=[{"id": "fixed-ratio", "sql": "SELECT 50.0"}],
    )

    with running_service(config_path) as base_url, httpx.Client(
        base_url=base_url, trust_env=False
    ) as client:
        fixed_response = client.get("/api/v1/queries/fixed-ratio")
        deletion_response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert fixed_response.status_code == 200
    assert fixed_response.json()["value"] == 50.0
    assert deletion_response.status_code == 200
    assert deletion_response.json()["value"] == 25.0


def test_unknown_published_query_returns_a_sanitized_404(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(database, config_path)

    with running_service(config_path) as base_url, httpx.Client(
        base_url=base_url, trust_env=False
    ) as client:
        response = client.get("/api/v1/queries/not-configured")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "query_not_found",
            "message": "Published Query not found",
        }
    }


def test_documentation_and_health_endpoints_are_public(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(database, config_path)

    with running_service(config_path) as base_url, httpx.Client(
        base_url=base_url, trust_env=False
    ) as client:
        health_response = client.get("/healthz")
        docs_response = client.get("/docs")
        openapi_response = client.get("/openapi.json")

    assert health_response.status_code == 200
    assert health_response.json() == {"status": "ok"}
    assert docs_response.status_code == 200
    assert openapi_response.status_code == 200
    assert "/api/v1/queries/{query_id}" in openapi_response.json()["paths"]


def test_supplied_database_returns_the_historical_result_without_modification(
    tmp_path: Path,
) -> None:
    database = ROOT / "tests/fixtures/extend.db"
    config_path = tmp_path / "config.yaml"
    write_config(database, config_path)
    hash_before = hashlib.sha256(database.read_bytes()).hexdigest()

    with running_service(config_path) as base_url, httpx.Client(
        base_url=base_url, trust_env=False
    ) as client:
        response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert response.status_code == 200
    result = response.json()
    expected_value = 25.38 if result["period"] == "2026-12" else 0.0
    assert result == {
        "value": expected_value,
        "unit": "percent",
        "period": current_utc_month(),
    }
    assert hashlib.sha256(database.read_bytes()).hexdigest() == hash_before
