"""Alembic: a fresh database migrated to head matches the models exactly; an old create_all database is adopted."""
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from firm.db.migrate import upgrade
from firm.db.models import Base, make_session_factory


def diffs(url):
    eng = create_engine(url)
    with eng.connect() as c:
        out = compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), Base.metadata)
    eng.dispose()
    return out


def test_fresh_database_matches_models(tmp_path):
    url = f"sqlite:///{tmp_path / 'new.db'}"
    upgrade(url)
    assert diffs(url) == []
    upgrade(url)                                                   # idempotent


def test_existing_create_all_database_is_stamped(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    make_session_factory(url)                                      # how Phases 2-4 created it
    upgrade(url)
    eng = create_engine(url)
    assert "alembic_version" in inspect(eng).get_table_names()
    with eng.connect() as c:
        assert MigrationContext.configure(c).get_current_revision() is not None
    eng.dispose()
