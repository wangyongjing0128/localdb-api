import logging
import sqlite3
from contextlib import closing
from http import HTTPStatus
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from localdb_api.config import Settings

logger = logging.getLogger("localdb_api")

TRANSIENT_SQLITE_ERROR_CODES = frozenset(
    {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_IOERR,
    }
)


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def log_exception(message: str, error: Exception) -> None:
    logger.error(message, exc_info=(type(error), error, error.__traceback__))


class QueryResponse(BaseModel):
    value: float
    unit: Literal["percent"]
    period: str


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="LocalDB API")
    queries = {query.id: query.executable_sql for query in settings.queries}

    @app.exception_handler(StarletteHTTPException)
    def http_error(_request: Request, error: StarletteHTTPException) -> JSONResponse:
        try:
            message = HTTPStatus(error.status_code).phrase
        except ValueError:
            message = "Request failed"
        code = "not_found" if error.status_code == 404 else "http_error"
        return error_response(error.status_code, code, message)

    @app.exception_handler(Exception)
    def unexpected_error(_request: Request, error: Exception) -> JSONResponse:
        log_exception("Unhandled Query API failure", error)
        return error_response(500, "internal_error", "Internal server error")

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/queries/{query_id}", response_model=QueryResponse)
    def execute_query(query_id: str) -> QueryResponse | JSONResponse:
        if query_id not in queries:
            return error_response(404, "query_not_found", "Published Query not found")
        sql = queries[query_id]

        try:
            with closing(settings.database.connect_read_only()) as connection:
                row = connection.execute(sql).fetchone()
        except sqlite3.Error as error:
            if error.sqlite_errorcode not in TRANSIENT_SQLITE_ERROR_CODES:
                raise
            log_exception("Source Database query failed", error)
            return error_response(
                503,
                "database_unavailable",
                "Source Database temporarily unavailable",
            )

        if row is None:
            raise RuntimeError("Published Query returned no result")

        return QueryResponse(value=float(row[0]), unit="percent", period=row[1])

    return app
