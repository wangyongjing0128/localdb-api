import logging
import sqlite3
from contextlib import closing
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from localdb_api.config import Settings

logger = logging.getLogger("localdb_api")


class QueryResponse(BaseModel):
    value: float
    unit: Literal["percent"]
    period: str


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="LocalDB API")
    queries = {query.id: query.sql for query in settings.queries}

    @app.exception_handler(Exception)
    def unexpected_error(_request: Request, error: Exception) -> JSONResponse:
        logger.error(
            "Unhandled Query API failure",
            exc_info=(type(error), error, error.__traceback__),
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": {"code": "internal_error", "message": "Internal server error"}
            },
        )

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
        sql = queries[query_id].strip().removesuffix(";")

        database_uri = settings.database.path.resolve().as_uri() + "?mode=ro"
        try:
            with closing(
                sqlite3.connect(database_uri, uri=True, timeout=2.0)
            ) as connection:
                connection.execute("PRAGMA query_only = ON")
                row = connection.execute(
                    f"SELECT ({sql}) AS value, strftime('%Y-%m', 'now') AS period"
                ).fetchone()
        except sqlite3.Error as error:
            logger.error(
                "Source Database query failed",
                exc_info=(type(error), error, error.__traceback__),
            )
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "code": "database_unavailable",
                        "message": "Source Database temporarily unavailable",
                    }
                },
            )

        if row is None:
            raise RuntimeError("Published Query returned no result")

        return QueryResponse(value=float(row[0]), unit="percent", period=row[1])

    return app
