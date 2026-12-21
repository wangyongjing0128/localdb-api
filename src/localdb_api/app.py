import logging
import math
import sqlite3
import time
from collections import deque
from contextlib import closing
from http import HTTPStatus
from threading import BoundedSemaphore, Lock
from typing import Literal, NamedTuple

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
        sqlite3.SQLITE_INTERRUPT,
    }
)


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def database_unavailable_response() -> JSONResponse:
    return error_response(
        503,
        "database_unavailable",
        "Source Database temporarily unavailable",
    )


def log_exception(message: str, error: Exception) -> None:
    logger.error(message, exc_info=(type(error), error, error.__traceback__))


class QueryResponse(BaseModel):
    value: float
    unit: Literal["percent"]
    period: str


class CachedResponse(NamedTuple):
    expires_at: float
    response: QueryResponse


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="LocalDB API")
    queries = {query.id: query.executable_sql for query in settings.queries}
    cache: dict[str, CachedResponse] = {}
    cache_lock = Lock()
    request_history: dict[str, deque[float]] = {}
    rate_limit_lock = Lock()
    last_history_prune = time.monotonic()
    query_slots = BoundedSemaphore(settings.runtime.max_concurrent_queries)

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
    def execute_query(request: Request, query_id: str) -> QueryResponse | JSONResponse:
        nonlocal last_history_prune

        client_ip = request.client.host if request.client is not None else "unknown"
        now = time.monotonic()
        with rate_limit_lock:
            window_start = now - settings.runtime.rate_limit_window_seconds
            if now - last_history_prune >= settings.runtime.rate_limit_window_seconds:
                for ip, entries in list(request_history.items()):
                    if not entries or entries[-1] <= window_start:
                        del request_history[ip]
                last_history_prune = now
            history = request_history.setdefault(client_ip, deque())
            while history and history[0] <= window_start:
                history.popleft()
            if len(history) >= settings.runtime.rate_limit_requests:
                retry_after = max(1, math.ceil(history[0] - window_start))
                limited_response = error_response(
                    429, "rate_limit_exceeded", "Too many requests"
                )
                limited_response.headers["Retry-After"] = str(retry_after)
                return limited_response
            history.append(now)

        if query_id not in queries:
            return error_response(404, "query_not_found", "Published Query not found")
        sql = queries[query_id]
        with cache_lock:
            cached = cache.get(query_id)
            if cached is not None and cached.expires_at > now:
                return cached.response
            cache.pop(query_id, None)

        if not query_slots.acquire(blocking=False):
            return database_unavailable_response()
        try:
            try:
                with closing(
                    settings.database.connect_read_only(
                        timeout=settings.runtime.query_timeout_seconds
                    )
                ) as connection:
                    deadline = (
                        time.monotonic() + settings.runtime.query_timeout_seconds
                    )
                    connection.set_progress_handler(
                        lambda: int(time.monotonic() >= deadline), 1000
                    )
                    row = connection.execute(sql).fetchone()
            except sqlite3.Error as error:
                if error.sqlite_errorcode not in TRANSIENT_SQLITE_ERROR_CODES:
                    raise
                log_exception("Source Database query failed", error)
                return database_unavailable_response()
        finally:
            query_slots.release()

        if row is None:
            raise RuntimeError("Published Query returned no result")

        response = QueryResponse(value=float(row[0]), unit="percent", period=row[1])
        if settings.runtime.cache_ttl_seconds > 0:
            with cache_lock:
                cache[query_id] = CachedResponse(
                    expires_at=time.monotonic() + settings.runtime.cache_ttl_seconds,
                    response=response,
                )
        return response

    return app
