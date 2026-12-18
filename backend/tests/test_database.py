import os
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from backend.app import database
from backend.app.config import Settings, get_settings


def test_database_url_masks_password():
    settings = Settings(
        _env_file=None,
        db_password="test-password",
    )

    url = settings.database_url

    assert url.drivername == "postgresql+pg8000"
    assert url.password == "test-password"
    assert "test-password" not in str(url)
    assert "***" in str(url)


def test_session_cleanup(monkeypatch):
    factory = MagicMock()
    session_context = factory.return_value

    monkeypatch.setattr(
        database,
        "get_session_factory",
        lambda: factory,
    )

    with contextmanager(database.get_session)() as session:
        assert session is session_context.__enter__.return_value

    session_context.__exit__.assert_called_once_with(
        None, None, None
    )


def test_session_cleanup_on_failure(monkeypatch):
    factory = MagicMock()
    session_context = factory.return_value
    session_context.__exit__.return_value = False

    monkeypatch.setattr(
        database,
        "get_session_factory",
        lambda: factory,
    )

    with pytest.raises(RuntimeError, match="Simulated failure"):
        with contextmanager(database.get_session)():
            raise RuntimeError("Simulated failure")

    session_context.__exit__.assert_called_once()


@pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="PostgreSQL integration test requires a running database",
)
def test_postgresql_connection():
    settings = get_settings()

    with contextmanager(database.get_session)() as session:
        result = session.execute(
            text("SELECT current_database(), current_user")
        ).one()

        assert result[0] == settings.db_name
        assert result[1] == settings.db_user

        assert session.execute(text("SELECT 1")).scalar_one() == 1
