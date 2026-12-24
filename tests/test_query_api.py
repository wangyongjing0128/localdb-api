import hashlib
import ipaddress
import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier
from typing import Iterator

import httpx
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_CONFIG = yaml.safe_load((ROOT / "config/example.yaml").read_text())
INVOICE_DELETION_RATIO_SQL = EXAMPLE_CONFIG["queries"][0]["sql"]


def current_utc_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def create_invoice_database(
    path: Path, valid_amounts: list[float], deleted_amounts: list[float]
) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE invoice (gross_amount TEXT, report_date TEXT)")
        connection.execute(
            "CREATE TABLE invoice2 (gross_amount TEXT, report_date TEXT)"
        )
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
    runtime: dict[str, object] | None = None,
) -> None:
    queries = [{"id": "invoice-deletion-ratio", "sql": INVOICE_DELETION_RATIO_SQL}]
    queries.extend(additional_queries or [])
    config: dict[str, object] = {
        "database": {"path": str(database)},
        "queries": queries,
    }
    if runtime is not None:
        config["runtime"] = runtime
    config_path.write_text(yaml.safe_dump(config))


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def non_loopback_ipv4_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.0.2.1", 80))
        address = sock.getsockname()[0]
    if ipaddress.ip_address(address).is_loopback:
        raise RuntimeError("A non-loopback test address is not available")
    return address


def resident_memory_bytes(process: subprocess.Popen[str]) -> int:
    try:
        status = Path(f"/proc/{process.pid}/status").read_text()
    except FileNotFoundError:
        pytest.skip("Process memory accounting requires Linux procfs")
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    raise AssertionError("The service process did not report its resident memory")


@contextmanager
def running_service(
    config_path: Path,
    log_path: Path | None = None,
    *,
    host: str = "127.0.0.1",
    connect_host: str | None = None,
) -> Iterator[tuple[str, subprocess.Popen[str]]]:
    port = available_port()
    log_handle = log_path.open("w") if log_path is not None else None
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "localdb_api",
            "--config",
            str(config_path),
            "--host",
            host,
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env=os.environ.copy(),
        stdout=log_handle if log_handle is not None else subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://{connect_host or host}:{port}"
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
                    raise RuntimeError(
                        "Service did not become healthy within 10 seconds"
                    )
                time.sleep(0.05)
        yield base_url, process
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        if log_handle is not None:
            log_handle.close()


@contextmanager
def running_client(
    config_path: Path,
    log_path: Path | None = None,
    *,
    host: str = "127.0.0.1",
    connect_host: str | None = None,
) -> Iterator[httpx.Client]:
    with (
        running_service(
            config_path, log_path, host=host, connect_host=connect_host
        ) as (base_url, _process),
        httpx.Client(base_url=base_url, trust_env=False) as client,
    ):
        yield client


def test_invoice_deletion_ratio_is_published(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(database, config_path)

    with running_client(config_path) as client:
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

    with running_client(config_path) as client:
        response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert response.status_code == 200
    assert response.json() == {
        "value": 0.0,
        "unit": "percent",
        "period": current_utc_month(),
    }


def test_ratio_rounds_to_two_decimals_and_ignores_other_utc_months(
    tmp_path: Path,
) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[7], deleted_amounts=[2])
    with sqlite3.connect(database) as connection:
        connection.execute("INSERT INTO invoice VALUES ('1000', '2000-01-15')")
        connection.execute("INSERT INTO invoice2 VALUES ('1000', '2000-01-15')")
    write_config(database, config_path)

    with running_client(config_path) as client:
        response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert response.status_code == 200
    assert response.json() == {
        "value": 22.22,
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

    with running_client(config_path) as client:
        fixed_response = client.get("/api/v1/queries/fixed-ratio")
        deletion_response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert fixed_response.status_code == 200
    assert fixed_response.json()["value"] == 50.0
    assert deletion_response.status_code == 200
    assert deletion_response.json()["value"] == 25.0


def test_published_query_accepts_one_trailing_semicolon(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(
        database,
        config_path,
        additional_queries=[{"id": "fixed-ratio", "sql": "SELECT 50.0;"}],
    )

    with running_client(config_path) as client:
        response = client.get("/api/v1/queries/fixed-ratio")

    assert response.status_code == 200
    assert response.json()["value"] == 50.0


def test_unknown_published_query_returns_a_sanitized_404(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(database, config_path)

    with running_client(config_path) as client:
        response = client.get("/api/v1/queries/not-configured")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "query_not_found",
            "message": "Published Query not found",
        }
    }


def test_unknown_route_uses_the_sanitized_error_contract(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(database, config_path)

    with running_client(config_path) as client:
        response = client.get("/not-a-route")

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "not_found", "message": "Not Found"}}


def test_documentation_and_health_endpoints_are_public(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(database, config_path)

    with running_client(config_path) as client:
        health_response = client.get("/healthz")
        docs_response = client.get("/docs")
        openapi_response = client.get("/openapi.json")

    assert health_response.status_code == 200
    assert health_response.json() == {"status": "ok"}
    assert docs_response.status_code == 200
    assert openapi_response.status_code == 200
    assert "/api/v1/queries/{query_id}" in openapi_response.json()["paths"]


def test_source_database_returns_the_expected_result_without_modification(
    tmp_path: Path,
) -> None:
    database = ROOT / "tests/fixtures/extend.db"
    config_path = tmp_path / "config.yaml"
    write_config(database, config_path)
    hash_before = hashlib.sha256(database.read_bytes()).hexdigest()

    with running_client(config_path) as client:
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


def test_configuration_changes_require_a_restart(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(
        database,
        config_path,
        additional_queries=[{"id": "fixed-ratio", "sql": "SELECT 50.0"}],
    )

    with running_client(config_path) as client:
        before_change = client.get("/api/v1/queries/fixed-ratio")
        write_config(
            database,
            config_path,
            additional_queries=[{"id": "fixed-ratio", "sql": "SELECT 75.0"}],
        )
        before_restart = client.get("/api/v1/queries/fixed-ratio")

    with running_client(config_path) as client:
        after_restart = client.get("/api/v1/queries/fixed-ratio")

    assert before_change.json()["value"] == 50.0
    assert before_restart.json()["value"] == 50.0
    assert after_restart.json()["value"] == 75.0


def test_invoice_deletion_ratio_uses_report_date_indexes(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE INDEX idx_invoice_report_date ON invoice(report_date)"
        )
        connection.execute(
            "CREATE INDEX idx_invoice2_report_date ON invoice2(report_date)"
        )
        plan = connection.execute(
            "EXPLAIN QUERY PLAN "
            f"SELECT ({INVOICE_DELETION_RATIO_SQL}) AS value, "
            "strftime('%Y-%m', 'now') AS period"
        ).fetchall()

    descriptions = [row[3] for row in plan]
    assert any(
        description.startswith("SEARCH invoice USING INDEX idx_invoice_report_date")
        for description in descriptions
    )
    assert any(
        description.startswith("SEARCH invoice2 USING INDEX idx_invoice2_report_date")
        for description in descriptions
    )
    assert not any(
        description.startswith("SCAN invoice") for description in descriptions
    )


def test_unexpected_failure_returns_a_sanitized_500(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    log_path = tmp_path / "service.log"
    create_invoice_database(database, valid_amounts=[], deleted_amounts=[])
    write_config(
        database,
        config_path,
        additional_queries=[{"id": "invalid-result", "sql": "SELECT NULL"}],
    )

    with running_client(config_path, log_path) as client:
        response = client.get("/api/v1/queries/invalid-result")

    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "Internal server error"}
    }
    assert str(database) not in response.text
    assert "SELECT NULL" not in response.text
    assert "Traceback" not in response.text
    log_output = log_path.read_text()
    assert "Unhandled Query API failure" in log_output
    assert "TypeError" in log_output


def test_unavailable_source_database_returns_a_sanitized_503(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    log_path = tmp_path / "service.log"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(database, config_path)

    with running_client(config_path, log_path) as client:
        database.rename(tmp_path / "unavailable.db")
        response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "database_unavailable",
            "message": "Source Database temporarily unavailable",
        }
    }
    assert str(database) not in response.text
    assert "Traceback" not in response.text
    log_output = log_path.read_text()
    assert "Source Database query failed" in log_output
    assert "OperationalError" in log_output


def test_permanent_sqlite_failure_returns_a_sanitized_500(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(database, config_path)

    with running_client(config_path) as client:
        with sqlite3.connect(database) as connection:
            connection.execute("DROP TABLE invoice2")
        response = client.get("/api/v1/queries/invoice-deletion-ratio")

    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "Internal server error"}
    }
    assert str(database) not in response.text
    assert "Traceback" not in response.text


def test_locked_source_database_times_out_with_503(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(database, config_path)

    with running_client(config_path) as client:
        blocker = sqlite3.connect(database)
        try:
            blocker.execute("BEGIN EXCLUSIVE")
            response = client.get("/api/v1/queries/invoice-deletion-ratio", timeout=5.0)
        finally:
            blocker.close()

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "database_unavailable",
            "message": "Source Database temporarily unavailable",
        }
    }
    assert str(database) not in response.text
    assert "Traceback" not in response.text


def test_cache_expiry_preserves_each_value_and_period_snapshot(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(database, config_path, runtime={"cache_ttl_seconds": 0.5})

    with running_client(config_path) as client:
        first_response = client.get("/api/v1/queries/invoice-deletion-ratio")
        with sqlite3.connect(database) as connection:
            connection.execute("UPDATE invoice SET gross_amount = '25'")
            connection.execute("UPDATE invoice2 SET gross_amount = '75'")
        cached_response = client.get("/api/v1/queries/invoice-deletion-ratio")

        deadline = time.monotonic() + 3
        while True:
            fresh_response = client.get("/api/v1/queries/invoice-deletion-ratio")
            if fresh_response.json().get("value") == 75.0:
                break
            if time.monotonic() >= deadline:
                raise AssertionError("Cached Query API result did not expire")
            time.sleep(0.05)

    expected_original = {
        "value": 25.0,
        "unit": "percent",
        "period": current_utc_month(),
    }
    assert first_response.status_code == 200
    assert first_response.json() == expected_original
    assert cached_response.status_code == 200
    assert cached_response.json() == expected_original
    assert fresh_response.status_code == 200
    assert fresh_response.json() == {
        "value": 75.0,
        "unit": "percent",
        "period": current_utc_month(),
    }


def test_per_ip_rate_limit_returns_a_sanitized_429(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(
        database,
        config_path,
        runtime={"rate_limit_requests": 2, "rate_limit_window_seconds": 60},
    )

    with running_client(config_path) as client:
        responses = [
            client.get("/api/v1/queries/invoice-deletion-ratio") for _ in range(3)
        ]

    assert [response.status_code for response in responses] == [200, 200, 429]
    limited_response = responses[-1]
    assert limited_response.json() == {
        "error": {"code": "rate_limit_exceeded", "message": "Too many requests"}
    }
    assert 1 <= int(limited_response.headers["Retry-After"]) <= 60
    assert str(database) not in limited_response.text
    assert "Traceback" not in limited_response.text


def test_expired_client_rate_limit_state_does_not_accumulate(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(
        database,
        config_path,
        runtime={"rate_limit_requests": 1, "rate_limit_window_seconds": 0.05},
    )

    with (
        running_service(config_path, tmp_path / "service.log") as (
            base_url,
            process,
        ),
        httpx.Client(base_url=base_url, trust_env=False) as client,
    ):

        def exercise_client_batch(batch: int) -> None:
            for index in range(2000):
                client_ip = f"10.{batch}.{index // 255}.{index % 255 + 1}"
                response = client.get(
                    "/api/v1/queries/invoice-deletion-ratio",
                    headers={"X-Forwarded-For": client_ip},
                )
                assert response.status_code == 200
            time.sleep(0.1)
            # A fresh request after the window expires must retire inactive clients.
            response = client.get(
                "/api/v1/queries/invoice-deletion-ratio",
                headers={"X-Forwarded-For": f"10.{batch}.255.254"},
            )
            assert response.status_code == 200

        exercise_client_batch(1)
        baseline_memory = resident_memory_bytes(process)
        for batch in range(2, 7):
            exercise_client_batch(batch)
        final_memory = resident_memory_bytes(process)

    allowance = 2 * 1024 * 1024
    assert final_memory <= baseline_memory + allowance, (
        "Retired client histories accumulated in the long-running service: "
        f"RSS grew from {baseline_memory} to {final_memory} bytes"
    )


def test_local_proxy_uses_the_client_address_appended_by_nginx(
    tmp_path: Path,
) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(
        database,
        config_path,
        runtime={"rate_limit_requests": 1, "rate_limit_window_seconds": 60},
    )

    with running_client(config_path) as client:
        first_response = client.get(
            "/api/v1/queries/invoice-deletion-ratio",
            headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.20"},
        )
        spoofed_chain_response = client.get(
            "/api/v1/queries/invoice-deletion-ratio",
            headers={"X-Forwarded-For": "198.51.100.2, 203.0.113.20"},
        )
        other_client_response = client.get(
            "/api/v1/queries/invoice-deletion-ratio",
            headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.21"},
        )

    assert first_response.status_code == 200
    assert spoofed_chain_response.status_code == 429
    assert other_client_response.status_code == 200


def test_direct_non_loopback_callers_cannot_spoof_their_rate_limit_ip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(
        database,
        config_path,
        runtime={"rate_limit_requests": 1, "rate_limit_window_seconds": 60},
    )
    direct_address = non_loopback_ipv4_address()

    with running_client(
        config_path, host="0.0.0.0", connect_host=direct_address
    ) as client:
        first_response = client.get(
            "/api/v1/queries/invoice-deletion-ratio",
            headers={"X-Forwarded-For": "203.0.113.30"},
        )
        spoofed_response = client.get(
            "/api/v1/queries/invoice-deletion-ratio",
            headers={"X-Forwarded-For": "203.0.113.31"},
        )

    assert first_response.status_code == 200
    assert spoofed_response.status_code == 429


def test_slow_database_query_times_out_with_a_sanitized_503(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    slow_sql = """
        WITH RECURSIVE numbers(value) AS (
            SELECT 1
            UNION ALL
            SELECT value + 1 FROM numbers WHERE value < 10000000
        )
        SELECT COUNT(*) FROM numbers
    """
    write_config(
        database,
        config_path,
        additional_queries=[{"id": "slow-query", "sql": slow_sql}],
        runtime={"cache_ttl_seconds": 0, "query_timeout_seconds": 0.05},
    )

    with running_client(config_path) as client:
        response = client.get("/api/v1/queries/slow-query", timeout=5.0)

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "database_unavailable",
            "message": "Source Database temporarily unavailable",
        }
    }
    assert slow_sql not in response.text
    assert str(database) not in response.text
    assert "Traceback" not in response.text


def test_concurrency_limit_rejects_work_when_database_slots_are_full(
    tmp_path: Path,
) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    slow_sql = """
        WITH RECURSIVE numbers(value) AS (
            SELECT 1
            UNION ALL
            SELECT value + 1 FROM numbers WHERE value < 10000000
        )
        SELECT COUNT(*) FROM numbers
    """
    write_config(
        database,
        config_path,
        additional_queries=[{"id": "slow-query", "sql": slow_sql}],
        runtime={
            "cache_ttl_seconds": 0,
            "rate_limit_requests": 10,
            "max_concurrent_queries": 1,
            "query_timeout_seconds": 10,
        },
    )

    with running_client(config_path) as client:
        start_together = Barrier(2)

        def execute_slow_query() -> httpx.Response:
            start_together.wait(timeout=5)
            return client.get("/api/v1/queries/slow-query", timeout=15.0)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(execute_slow_query) for _ in range(2)]
            responses = [future.result(timeout=20) for future in futures]

    assert sorted(response.status_code for response in responses) == [200, 503]
    saturated_response = next(
        response for response in responses if response.status_code == 503
    )
    assert saturated_response.json() == {
        "error": {
            "code": "database_unavailable",
            "message": "Source Database temporarily unavailable",
        }
    }
    assert str(database) not in saturated_response.text
    assert "Traceback" not in saturated_response.text


def test_defaults_cache_results_and_allow_sixty_requests_per_ip(
    tmp_path: Path,
) -> None:
    database = tmp_path / "source.db"
    config_path = tmp_path / "config.yaml"
    create_invoice_database(database, valid_amounts=[75], deleted_amounts=[25])
    write_config(database, config_path)

    with running_client(config_path) as client:
        first_response = client.get("/api/v1/queries/invoice-deletion-ratio")
        with sqlite3.connect(database) as connection:
            connection.execute("UPDATE invoice SET gross_amount = '25'")
            connection.execute("UPDATE invoice2 SET gross_amount = '75'")
        cached_responses = [
            client.get("/api/v1/queries/invoice-deletion-ratio") for _ in range(59)
        ]
        limited_response = client.get("/api/v1/queries/invoice-deletion-ratio")

    expected_cached = {
        "value": 25.0,
        "unit": "percent",
        "period": current_utc_month(),
    }
    assert first_response.status_code == 200
    assert first_response.json() == expected_cached
    assert all(response.status_code == 200 for response in cached_responses)
    assert all(response.json() == expected_cached for response in cached_responses)
    assert limited_response.status_code == 429
    assert 1 <= int(limited_response.headers["Retry-After"]) <= 60
