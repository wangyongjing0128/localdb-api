#!/usr/bin/env python3
"""Smoke-test a built image through its real process and public HTTP seam."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUERY_PATH = "/api/v1/queries/invoice-deletion-ratio"


def run(*command: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({' '.join(command)}):\n{result.stdout}{result.stderr}"
        )
    return result


def request_json(opener: urllib.request.OpenerDirector, url: str) -> object:
    with opener.open(url, timeout=2) as response:
        if response.status != 200:
            raise AssertionError(f"Expected HTTP 200 from {url}, got {response.status}")
        return json.load(response)


def wait_until_healthy(
    opener: urllib.request.OpenerDirector, base_url: str, container: str
) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = run(
            "docker", "inspect", "--format", "{{.State.Running}}", container
        ).stdout.strip()
        if state != "true":
            raise RuntimeError("Container exited before becoming healthy")
        try:
            if request_json(opener, base_url + "/healthz") == {"status": "ok"}:
                return
        except (OSError, ValueError, AssertionError):
            pass
        time.sleep(0.1)
    raise RuntimeError("Container did not become healthy within 30 seconds")


def assert_write_denied(container: str, path: str) -> None:
    code = """
import sys
try:
    open(sys.argv[1], "ab").close()
except OSError as error:
    print(f"Write denied for {sys.argv[1]}: {error.strerror}")
else:
    raise SystemExit(f"Write unexpectedly succeeded for {sys.argv[1]}")
"""
    run("docker", "exec", container, "python", "-c", code, path)


def storage_hashes(data_dir: Path) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(data_dir.iterdir())
        if path.is_file()
    }


def smoke_test(image: str) -> None:
    if shutil.which("docker") is None:
        raise RuntimeError("Docker CLI is required for the container smoke test")

    architecture = run(
        "docker", "image", "inspect", "--format", "{{.Architecture}}", image
    ).stdout.strip()
    if architecture != "amd64":
        raise AssertionError(f"Expected a linux/amd64 image, got {architecture}")

    container = ""
    writer: sqlite3.Connection | None = None
    succeeded = False
    with tempfile.TemporaryDirectory(prefix="localdb-api-container-smoke-") as temp:
        temp_path = Path(temp)
        temp_path.chmod(0o755)
        data_dir = temp_path / "data"
        data_dir.mkdir(mode=0o755)
        database = data_dir / "extend.db"

        writer = sqlite3.connect(database)
        if writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise RuntimeError("Could not create a WAL-mode Source Database")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE invoice (gross_amount TEXT, report_date TEXT)")
        writer.execute("CREATE TABLE invoice2 (gross_amount TEXT, report_date TEXT)")
        report_date = f"{datetime.now(timezone.utc):%Y-%m}-15"
        writer.execute("INSERT INTO invoice VALUES ('75', ?)", (report_date,))
        writer.execute("INSERT INTO invoice2 VALUES ('25', ?)", (report_date,))
        writer.commit()
        sidecars = [Path(f"{database}-wal"), Path(f"{database}-shm")]
        if not all(path.exists() for path in sidecars):
            raise RuntimeError("The live WAL and shared-memory files were not created")
        for storage_path in [database, *sidecars]:
            storage_path.chmod(0o644)

        config = temp_path / "config.yaml"
        config_text = (ROOT / "config/example.yaml").read_text().replace(
            "cache_ttl_seconds: 60", "cache_ttl_seconds: 0"
        )
        config.write_text(config_text)
        config.chmod(0o644)
        hashes_before = storage_hashes(data_dir)

        name = f"localdb-api-smoke-{os.getpid()}"
        try:
            container = run(
                "docker",
                "run",
                "--detach",
                "--name",
                name,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=16m",
                "--publish",
                "127.0.0.1::8000",
                "--mount",
                f"type=bind,source={config},target=/config/config.yaml,readonly",
                "--mount",
                f"type=bind,source={data_dir},target=/data,readonly",
                image,
            ).stdout.strip()

            port_output = run("docker", "port", container, "8000/tcp").stdout.strip()
            if not port_output.startswith("127.0.0.1:"):
                raise AssertionError(f"Port is not loopback-only: {port_output}")
            port = port_output.rsplit(":", 1)[1]
            base_url = f"http://127.0.0.1:{port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            wait_until_healthy(opener, base_url, container)

            identity = run(
                "docker",
                "exec",
                container,
                "python",
                "-c",
                "import os; print(f'{os.getuid()}:{os.getgid()}')",
            ).stdout.strip()
            if identity != "10001:10001":
                raise AssertionError(f"Expected uid:gid 10001:10001, got {identity}")

            read_only = run(
                "docker",
                "inspect",
                "--format",
                "{{.HostConfig.ReadonlyRootfs}}",
                container,
            ).stdout.strip()
            if read_only != "true":
                raise AssertionError("Container root filesystem is not read-only")
            for write_path in [
                "/config/config.yaml",
                "/data/extend.db",
                "/data/container-write-check",
                "/container-write-check",
            ]:
                assert_write_denied(container, write_path)

            expected_period = datetime.now(timezone.utc).strftime("%Y-%m")
            first_response = request_json(opener, base_url + QUERY_PATH)
            if first_response != {
                "value": 25.0,
                "unit": "percent",
                "period": expected_period,
            }:
                raise AssertionError(f"Unexpected initial query response: {first_response}")
            if storage_hashes(data_dir) != hashes_before:
                raise AssertionError("Container startup/query changed Source Database storage")

            writer.execute(
                "UPDATE invoice SET gross_amount = '25' WHERE report_date = ?",
                (report_date,),
            )
            writer.execute(
                "UPDATE invoice2 SET gross_amount = '75' WHERE report_date = ?",
                (report_date,),
            )
            writer.commit()
            updated_response = request_json(opener, base_url + QUERY_PATH)
            if updated_response != {
                "value": 75.0,
                "unit": "percent",
                "period": expected_period,
            }:
                raise AssertionError(
                    f"External writer update was not visible: {updated_response}"
                )

            processes = run(
                "docker", "top", container, "-eo", "pid,ppid,args"
            ).stdout.splitlines()
            application_processes = [line for line in processes[1:] if line.strip()]
            if len(application_processes) != 1:
                raise AssertionError(
                    f"Expected one application process, got: {application_processes}"
                )
            if "localdb_api" not in application_processes[0]:
                raise AssertionError(
                    f"Unexpected container entrypoint: {application_processes[0]}"
                )
            succeeded = True
            print(
                "Container smoke test passed: linux/amd64, uid/gid 10001, "
                "read-only config and WAL storage, one process, public HTTP 200."
            )
        finally:
            if container:
                if not succeeded:
                    logs = subprocess.run(
                        ["docker", "logs", container],
                        check=False,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    print(logs.stdout, file=sys.stderr)
                run("docker", "rm", "--force", container)
            if writer is not None:
                writer.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: tests/container_smoke.py IMAGE")
    smoke_test(sys.argv[1])
