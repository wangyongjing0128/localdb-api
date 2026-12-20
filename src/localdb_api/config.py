from pathlib import Path

import yaml
from pydantic import BaseModel


class DatabaseSettings(BaseModel):
    path: Path


class PublishedQuery(BaseModel):
    id: str
    sql: str


class Settings(BaseModel):
    database: DatabaseSettings
    queries: list[PublishedQuery]


def load_settings(path: Path) -> Settings:
    return Settings.model_validate(yaml.safe_load(path.read_text()))
