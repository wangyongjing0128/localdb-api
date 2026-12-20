import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, field_validator, model_validator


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


class PublishedQuery(BaseModel):
    id: str
    sql: str

    @field_validator("sql")
    @classmethod
    def require_nonempty_sql(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Published Query SQL must not be empty")
        return value


class Settings(BaseModel):
    database: DatabaseSettings
    queries: list[PublishedQuery]

    @model_validator(mode="after")
    def require_unique_query_ids(self) -> Self:
        query_ids = [query.id for query in self.queries]
        if len(query_ids) != len(set(query_ids)):
            raise ValueError("Published Query identifiers must be unique")
        return self


def load_settings(path: Path) -> Settings:
    settings = Settings.model_validate(yaml.safe_load(path.read_text()))
    database_uri = settings.database.path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database_uri, uri=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("SELECT 1").fetchone()
        connection.set_authorizer(read_only_sqlite_authorizer)
        for query in settings.queries:
            connection.execute("EXPLAIN " + query.sql).fetchall()
    return settings
