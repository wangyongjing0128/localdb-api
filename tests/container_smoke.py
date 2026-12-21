#!/usr/bin/env python3
"""Smoke-test a built image through Compose and the public HTTP seam."""

import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUERY_PATH = "/api/v1/queries/invoice-deletion-ratio"


def run(
    *command: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({' '.join(command)}):\n{result.stdout}{result.stderr}"
        )
    return result


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def request_with_status(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, object]:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        response = opener.open(request, timeout=5)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, json.load(error)
    with response:
        return response.status, json.load(response)


def request_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    headers: dict[str, str] | None = None,
) -> object:
    status, payload = request_with_status(opener, url, headers=headers)
    if status != 200:
        raise AssertionError(f"Expected HTTP 200 from {url}, got {status}: {payload}")
    return payload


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


def prepare_fixture_permissions(image: str, temp_path: Path) -> None:
    """Apply the documented owner-writer/setgid/group-10001 host recipe."""
    code = """
import os
import sys
from pathlib import Path

owner = int(sys.argv[1])
group = 10001
root = Path("/fixture")
for directory in [root / "config", root / "data"]:
    os.chown(directory, owner, group)
    os.chmod(directory, 0o2750)
for directory in [root / "config", root / "data"]:
    for path in directory.iterdir():
        if path.is_file():
            os.chown(path, owner, group)
            os.chmod(path, 0o640)
"""
    run(
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--user",
        "0:0",
        "--mount",
        f"type=bind,source={temp_path},target=/fixture",
        "--entrypoint",
        "python",
        image,
        "-c",
        code,
        str(os.getuid()),
    )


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
    cleanup_compose = False
    succeeded = False
    with tempfile.TemporaryDirectory(prefix="localdb-api-container-smoke-") as temp:
        temp_path = Path(temp)
        temp_path.chmod(0o755)
        data_dir = temp_path / "data"
        data_dir.mkdir()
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

        config_dir = temp_path / "config"
        config_dir.mkdir()
        config = config_dir / "config.yaml"
        config_text = (
            (ROOT / "config/example.yaml")
            .read_text()
            .replace("cache_ttl_seconds: 60", "cache_ttl_seconds: 0")
            .replace("rate_limit_requests: 60", "rate_limit_requests: 1")
        )
        config.write_text(config_text)
        prepare_fixture_permissions(image, temp_path)
        hashes_before = storage_hashes(data_dir)

        port = available_port()
        base_url = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        project = f"localdb-api-smoke-{os.getpid()}"
        override = temp_path / "compose.smoke.yaml"
        override.write_text(
            "services:\n  query-api:\n    image: " + json.dumps(image) + "\n"
        )
        compose_env = os.environ.copy()
        compose_env.update(
            {
                "LOCALDB_API_CONFIG_DIR": str(config_dir),
                "LOCALDB_API_DATA_DIR": str(data_dir),
                "LOCALDB_API_HOST_PORT": str(port),
            }
        )

        def compose(*arguments: str) -> subprocess.CompletedProcess[str]:
            return run(
                "docker",
                "compose",
                "--project-name",
                project,
                "--file",
                str(ROOT / "compose.yaml"),
                "--file",
                str(override),
                *arguments,
                env=compose_env,
            )

        try:
            compose("config", "--quiet")
            cleanup_compose = True
            compose("up", "--detach")
            container = compose("ps", "--quiet", "query-api").stdout.strip()
            if not container:
                raise RuntimeError("Compose did not create the query-api container")
            wait_until_healthy(opener, base_url, container)

            network_mode = run(
                "docker",
                "inspect",
                "--format",
                "{{.HostConfig.NetworkMode}}",
                container,
            ).stdout.strip()
            if network_mode != "host":
                raise AssertionError(f"Expected host networking, got {network_mode}")
            command = json.loads(
                run(
                    "docker", "inspect", "--format", "{{json .Config.Cmd}}", container
                ).stdout
            )
            if command[command.index("--host") + 1] != "127.0.0.1":
                raise AssertionError(f"Application is not loopback-only: {command}")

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
                "/config/container-write-check",
                "/data/extend.db",
                "/data/container-write-check",
                "/container-write-check",
            ]:
                assert_write_denied(container, write_path)

            expected_period = datetime.now(timezone.utc).strftime("%Y-%m")
            first_response = request_json(
                opener,
                base_url + QUERY_PATH,
                headers={"X-Forwarded-For": "198.51.100.10"},
            )
            if first_response != {
                "value": 25.0,
                "unit": "percent",
                "period": expected_period,
            }:
                raise AssertionError(
                    f"Unexpected initial query response: {first_response}"
                )
            if storage_hashes(data_dir) != hashes_before:
                raise AssertionError(
                    "Container startup/query changed Source Database storage"
                )

            writer.execute(
                "UPDATE invoice SET gross_amount = '25' WHERE report_date = ?",
                (report_date,),
            )
            writer.execute(
                "UPDATE invoice2 SET gross_amount = '75' WHERE report_date = ?",
                (report_date,),
            )
            writer.commit()
            updated_response = request_json(
                opener,
                base_url + QUERY_PATH,
                headers={"X-Forwarded-For": "198.51.100.11"},
            )
            expected_updated = {
                "value": 75.0,
                "unit": "percent",
                "period": expected_period,
            }
            if updated_response != expected_updated:
                raise AssertionError(
                    f"External writer update was not visible: {updated_response}"
                )

            old_inode = config.stat().st_ino
            replacement = config_dir / "config.yaml.new"
            replacement.write_text(
                config_text + "  - id: fixed-ratio\n    sql: SELECT 50.0\n"
            )
            replacement.chmod(0o640)
            replacement.replace(config)
            if config.stat().st_ino == old_inode:
                raise AssertionError("The smoke editor did not replace the YAML inode")
            compose("restart", "query-api")
            wait_until_healthy(opener, base_url, container)
            fixed_response = request_json(
                opener,
                base_url + "/api/v1/queries/fixed-ratio",
                headers={"X-Forwarded-For": "198.51.100.12"},
            )
            if fixed_response != {
                "value": 50.0,
                "unit": "percent",
                "period": expected_period,
            }:
                raise AssertionError(
                    f"Atomic YAML replacement did not survive restart: {fixed_response}"
                )

            client_a = {"X-Forwarded-For": "198.51.100.20"}
            first_a = request_with_status(
                opener, base_url + QUERY_PATH, headers=client_a
            )
            repeated_a = request_with_status(
                opener, base_url + QUERY_PATH, headers=client_a
            )
            other_client = request_with_status(
                opener,
                base_url + QUERY_PATH,
                headers={"X-Forwarded-For": "198.51.100.21"},
            )
            if first_a != (200, expected_updated):
                raise AssertionError(f"Unexpected first client response: {first_a}")
            if repeated_a != (
                429,
                {
                    "error": {
                        "code": "rate_limit_exceeded",
                        "message": "Too many requests",
                    }
                },
            ):
                raise AssertionError(f"Repeated client was not limited: {repeated_a}")
            if other_client != (200, expected_updated):
                raise AssertionError(
                    f"Distinct forwarded client shared a rate bucket: {other_client}"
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
                "Compose smoke test passed: linux/amd64, uid/gid 10001, host "
                "networking with loopback-only Uvicorn, read-only setgid/group-only "
                "config and WAL storage, atomic config restart, one process, "
                "distinct forwarded-client rate buckets, and public HTTP responses."
            )
        finally:
            if container and not succeeded:
                logs = subprocess.run(
                    ["docker", "logs", container],
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                print(logs.stdout, file=sys.stderr)
            if cleanup_compose:
                compose("down", "--volumes", "--remove-orphans")
            if writer is not None:
                writer.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: tests/container_smoke.py IMAGE")
    smoke_test(sys.argv[1])
