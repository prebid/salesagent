"""Engine construction loads the driver without opening a database connection."""

import pytest
from sqlalchemy import create_engine

from src.core.database.db_config import DatabaseConfig, sqlalchemy_url
from tests.helpers.settings_injection import inject_database


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg2"])
@pytest.mark.parametrize(
    "address",
    [
        "user:p%40ss@localhost:6543/test?sslmode=require",
        "user:p%40ss@/test?host=/cloudsql/project:region:instance",
    ],
)
def test_application_and_fixture_urls_use_the_same_driver(monkeypatch, scheme, address):
    dsn = f"{scheme}://{address}"
    inject_database(monkeypatch, database_url=dsn)
    url = DatabaseConfig.get_connection_string()
    assert url == sqlalchemy_url(dsn)
    engine = create_engine(url)
    assert engine.dialect.driver == "psycopg2"
    assert engine.url.password == "p@ss"
    assert engine.url.database == "test"
    assert url.endswith(f"://{address}")
