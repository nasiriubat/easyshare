"""Run Alembic migrations programmatically against the configured SQLite file."""
from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig

MIGRATIONS_DIR = Path(__file__).parent.parent / "migrations"


def alembic_config(db_path: Path) -> AlembicConfig:
    conf = AlembicConfig()
    conf.set_main_option("script_location", str(MIGRATIONS_DIR))
    conf.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return conf


def upgrade(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    command.upgrade(alembic_config(db_path), "head")


def revision(db_path: Path, message: str) -> None:
    command.revision(alembic_config(db_path), message=message, autogenerate=True)
