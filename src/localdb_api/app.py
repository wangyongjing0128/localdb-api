import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from localdb_api.config import Settings


class QueryResponse(BaseModel):
    value: float
    unit: Literal["percent"]
    period: str


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="LocalDB API")
    queries = {query.id: query.sql for query in settings.queries}

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/queries/{query_id}", response_model=QueryResponse)
    def execute_query(query_id: str) -> QueryResponse | JSONResponse:
        if query_id not in queries:
            return JSONResponse(
                status_code=404,
                content={
                    "error": {
                        "code": "query_not_found",
                        "message": "Published Query not found",
                    }
                },
            )
        sql = queries[query_id]

        database_uri = settings.database.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(database_uri, uri=True)) as connection:
            connection.execute("PRAGMA query_only = ON")
            row = connection.execute(sql).fetchone()

        if row is None:
            raise RuntimeError("Published Query returned no result")

        return QueryResponse(
            value=float(row[0]),
            unit="percent",
            period=datetime.now(timezone.utc).strftime("%Y-%m"),
        )

    return app
