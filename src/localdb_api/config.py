import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


READ_ONLY_SQLITE_ACTIONS = frozenset(
    {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
        sqlite3.SQLITE_RECURSIVE,
    }
)


def read_only_sqlite_authorizer(
    action: int,
    _arg1: str | None,
    _arg2: str | None,
    _database: str | None,
    _source: str | None,
) -> int:
    if action in READ_ONLY_SQLITE_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class DatabaseSettings(BaseModel):
    path: Path

    def connect_read_only(self, *, timeout: float) -> sqlite3.Connection:
        database_uri = self.path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(database_uri, uri=True, timeout=timeout)
        try:
            connection.execute("PRAGMA query_only = ON")
        except Exception:
            connection.close()
            raise
        return connection


class PublishedQuery(BaseModel):
    id: str
    sql: str

    @field_validator("sql")
    @classmethod
    def require_nonempty_sql(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Published Query SQL must not be empty")
        return value

    @property
    def executable_sql(self) -> str:
        statement = self.sql.strip().removesuffix(";")
        return f"SELECT ({statement}) AS value, strftime('%Y-%m', 'now') AS period"


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cache_ttl_seconds: float = Field(default=60.0, ge=0, allow_inf_nan=False)
    rate_limit_requests: int = Field(default=60, ge=1)
    rate_limit_window_seconds: float = Field(
        default=60.0, gt=0, allow_inf_nan=False
    )
    max_concurrent_queries: int = Field(default=4, ge=1)
    query_timeout_seconds: float = Field(
        default=2.0, gt=0, allow_inf_nan=False
    )


class Settings(BaseModel):
    database: DatabaseSettings
    queries: list[PublishedQuery]
    runtime: RuntimeSettings = Field(default_factory=RuntimeSettings)

    @model_validator(mode="after")
    def require_unique_query_ids(self) -> Self:
        query_ids = [query.id for query in self.queries]
        if len(query_ids) != len(set(query_ids)):
            raise ValueError("Published Query identifiers must be unique")
        return self


def load_validated_settings(path: Path) -> Settings:
    settings = Settings.model_validate(yaml.safe_load(path.read_text()))
    try:
        with closing(
            settings.database.connect_read_only(
                timeout=settings.runtime.query_timeout_seconds
            )
        ) as connection:
            connection.execute("PRAGMA schema_version").fetchone()
            connection.set_authorizer(read_only_sqlite_authorizer)
            for query in settings.queries:
                try:
                    connection.execute("EXPLAIN " + query.executable_sql).fetchall()
                except sqlite3.Error as error:
                    raise ValueError(
                        f"Invalid Published Query {query.id!r}: {error}"
                    ) from error
    except sqlite3.Error as error:
        raise ValueError(
            f"Invalid Source Database {settings.database.path}: {error}"
        ) from error
    return settings
