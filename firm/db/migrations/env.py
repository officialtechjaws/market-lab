"""Alembic environment. Run through firm.db.migrate (the API does it at start-up), or by hand:
    alembic -c firm/db/alembic.ini upgrade head          (DATABASE_URL from the environment / .env)"""
from __future__ import annotations

from alembic import context
from sqlalchemy import engine_from_config, pool

from firm.db.models import Base

config = context.config
target_metadata = Base.metadata


def run() -> None:
    conn = config.attributes.get("connection")
    if conn is not None:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    if not config.get_main_option("sqlalchemy.url"):
        from firm.config import settings
        config.set_main_option("sqlalchemy.url", settings().database_url)
    engine = engine_from_config(config.get_section(config.config_ini_section) or {}, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with engine.connect() as c:
        context.configure(connection=c, target_metadata=target_metadata, render_as_batch=True, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


run()
