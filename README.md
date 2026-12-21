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

## Deploy with Docker and existing Nginx

See the [repeatable deployment guide](docs/deployment.md) for selecting and anonymously pulling a verified version, the pinned Linux x86_64 image, host-networked Compose with a loopback-only application, a read-only host-mounted YAML directory and SQLite storage, WAL permissions, health checks, upgrades, and rollback. The [Nginx snippet](docs/deployment/nginx.conf.example) integrates with an existing HTTPS server; it does not install Nginx or manage certificates.

Maintainers publish explicitly versioned public GHCR images with the [release guide](docs/releasing.md). Release automation tests and smoke-checks the image before and after registry publication; it never deploys to user servers.

## Configuration and Source Database safety

Startup rejects an unreadable Source Database, duplicate Published Query identifiers, empty SQL, multiple statements, and non-read-only statements. Changes to YAML take effect only after a restart.

Run the service as a dedicated unprivileged user, not root. Grant that user read access to the YAML and Source Database, but do not grant it write access to the database or its directory. Let any external writer use a separate account with only the permissions it needs.

For a live SQLite database in WAL mode, mount and permission the database together with its `-wal` and `-shm` files. Read-only SQLite connections need consistent access to all three; verify the deployment as the service user rather than relying on root's ability to bypass filesystem permission checks.

Unexpected failures return a sanitized JSON 500 response. Database lock timeout and temporary unavailability return a sanitized JSON 503 response. SQL, paths, and stack traces remain in server-side diagnostics rather than public responses.

## Runtime protection

The optional `runtime` YAML section has these defaults:

```yaml
runtime:
  cache_ttl_seconds: 60
  rate_limit_requests: 60
  rate_limit_window_seconds: 60
  max_concurrent_queries: 4
  query_timeout_seconds: 2
```

Successful Published Query results are cached in process as one value/unit/UTC-period snapshot. The cache is keyed by Published Query identifier and expires using the configured lifetime; setting `cache_ttl_seconds` to `0` disables caching. Source Database changes become visible after expiry or a restart.

Each client IP receives a sliding-window request allowance. Requests over the allowance, including cache hits, return HTTP 429 with a sanitized `rate_limit_exceeded` error and a `Retry-After` header. Expired histories for inactive clients are pruned periodically so they cannot accumulate for the life of the process. Forwarded client addresses are accepted only when the immediate proxy peer is loopback (`127.0.0.1` or `::1`); ambient `FORWARDED_ALLOW_IPS` settings cannot broaden that trust. The supported Compose deployment uses Linux host networking with Uvicorn bound to `127.0.0.1`, so the existing host Nginx remains the trusted loopback hop. Configure Nginx to append the client address with `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`, and keep direct application access bound to the host loopback interface.

At most `max_concurrent_queries` database statements execute at once. A request that cannot obtain a query slot immediately receives the established sanitized HTTP 503 `database_unavailable` response rather than creating unbounded SQLite work. SQLite execution and lock waits use `query_timeout_seconds`; exceeding the limit interrupts execution and returns the same retryable 503 behavior.

Cache, request history, and query slots belong to the single Uvicorn process. No distributed cache or coordination service is used, and restarting the process resets this runtime state. Invalid, non-finite, or unknown runtime settings prevent startup.

## Test and typecheck

```bash
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m pytest
.venv/bin/python -m mypy
```

Tests start the real service process and interact with it over HTTP. The supplied `extend.db` is an authorized read-only integration fixture; generated databases cover deterministic edge cases.
