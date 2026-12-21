# LocalDB API

LocalDB API publishes preconfigured, read-only SQLite queries through an anonymous HTTP Query API. Callers execute Published Queries by identifier; they cannot submit SQL or query parameters.

The first Published Query returns the Invoice Deletion Ratio for the current UTC calendar month.

## Run locally

Python 3.11 or newer is required.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

Copy `config/example.yaml`, change its database path to a readable SQLite file, then start the service:

```bash
.venv/bin/localdb-api --config config/example.yaml --host 127.0.0.1 --port 8000
```

Query the Invoice Deletion Ratio:

```bash
curl http://127.0.0.1:8000/api/v1/queries/invoice-deletion-ratio
```

The response contains a numeric `value`, `unit` set to `percent`, and the UTC `period` in `YYYY-MM` form. Interactive documentation is available at `/docs`; the health endpoint is `/healthz`.

## Configuration and Source Database safety

Startup rejects an unreadable Source Database, duplicate Published Query identifiers, empty SQL, multiple statements, and non-read-only statements. Changes to YAML take effect only after a restart.

Run the service as a dedicated unprivileged user, not root. Grant that user read access to the YAML and Source Database, but do not grant it write access to the database or its directory. Let any external writer use a separate account with only the permissions it needs.

For a live SQLite database in WAL mode, mount and permission the database together with its `-wal` and `-shm` files. Read-only SQLite connections need consistent access to all three; verify the deployment as the service user rather than relying on root's ability to bypass filesystem permission checks.

Unexpected failures return a sanitized JSON 500 response. Database lock timeout and temporary unavailability return a sanitized JSON 503 response. SQL, paths, and stack traces remain in server-side diagnostics rather than public responses.

## Test and typecheck

```bash
.venv/bin/python -m pytest
.venv/bin/python -m mypy
```

Tests start the real service process and interact with it over HTTP. The supplied `extend.db` is an authorized read-only integration fixture; generated databases cover deterministic edge cases.
