import os

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

os.environ.setdefault("COMPANY_DOMAINS", "acme.com")
os.environ.setdefault("TIMEZONE", "America/New_York")

from app.config import Settings, get_settings  # noqa: E402
from app.db.models import Base  # noqa: E402

# Tests must not read the developer's .env (real Slack/Airtable/Claude credentials change behaviour).
Settings.model_config["env_file"] = None


@compiles(JSONB, "sqlite")
def _jsonb_as_json(type_, compiler, **kw):
    return "JSON"


@pytest.fixture(autouse=True)
def _fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as s:
        yield s
