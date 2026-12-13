"""Schema migrations (Alembic). The API runs `upgrade(url)` at start-up.

A database created before migrations existed (Phases 2-4 used create_all) already has every table of the baseline,
so it is stamped at the baseline first and then upgraded normally. Change a model? Generate a revision:
    alembic -c firm/db/alembic.ini revision --autogenerate -m "what changed"   and review it before committing."""
from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

log = logging.getLogger("firm.db")
HERE = Path(__file__).resolve().parent
BASELINE = "0001"


def config(url: str) -> Config:
    cfg = Config(str(HERE / "alembic.ini"))
    cfg.set_main_option("script_location", str(HERE / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def upgrade(url: str) -> str:
    cfg = config(url)
    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    if "alembic_version" not in tables and "strategies" in tables:
        log.info("existing database without migration history: stamping baseline %s", BASELINE)
        command.stamp(cfg, BASELINE)
    command.upgrade(cfg, "head")
    return "head"
