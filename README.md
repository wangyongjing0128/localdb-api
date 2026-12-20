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

## Test and typecheck

```bash
.venv/bin/python -m pytest
.venv/bin/python -m mypy
```

Tests start the real service process and interact with it over HTTP. The supplied `extend.db` is an authorized read-only integration fixture; generated databases cover deterministic edge cases.
