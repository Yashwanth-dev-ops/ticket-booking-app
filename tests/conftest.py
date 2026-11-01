"""Test setup.

Tests run against a real PostgreSQL database and Redis, because the
booking logic depends on real database locking. By default they use:
  TB_DATABASE_URL = postgresql+psycopg://ticketing:ticketing@localhost:5432/ticketing_test
  TB_REDIS_URL    = redis://localhost:6379/15
Override them with environment variables (for example in CI).
"""

import os
import re
import tempfile
from datetime import timedelta

os.environ.setdefault("TB_DATABASE_URL", "postgresql+psycopg://ticketing:ticketing@localhost:5432/ticketing_test")
os.environ.setdefault("TB_REDIS_URL", "redis://localhost:6379/15")
os.environ.update({
    "TB_ENV": "test",
    "TB_SECRET_KEY": "test-secret-key",
    "TB_QUEUE_SYNC": "true",
    "TB_EMAIL_BACKEND": "memory",
    "TB_STORAGE_BACKEND": "local",
    "TB_LOCAL_MEDIA_DIR": tempfile.mkdtemp(prefix="tb-media-"),
    "TB_LOG_JSON": "false",
    "TB_LOG_LEVEL": "WARNING",
})

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import emailer  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Event, EventStatus, Role, User, utcnow  # noqa: E402
from app.redis_client import get_redis  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.events import parse_seat_layout, replace_seats  # noqa: E402

PASSWORD = "correct-horse-battery"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="session", autouse=True)
def database_schema():
    """Build the schema with the real migrations, so they are tested too."""
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "migrations"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def clean_state():
    with engine.begin() as conn:
        tables = conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'"
        )).scalars().all()
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
    get_redis().flushdb()
    emailer.sent_messages.clear()
    yield


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def make_user(db, email: str, role: Role = Role.CUSTOMER, name: str = "Test User") -> User:
    user = User(email=email, full_name=name, password_hash=hash_password(PASSWORD), role=role)
    db.add(user)
    db.commit()
    return user


def make_event(db, organizer: User, layout: str = "A 1 5 100", days: int = 10, publish: bool = True) -> Event:
    event = Event(
        organizer_id=organizer.id, title="Test Concert", description="", venue="Test Hall", city="Hyderabad",
        starts_at=utcnow() + timedelta(days=days), status=EventStatus.DRAFT,
    )
    db.add(event)
    db.flush()
    replace_seats(db, event, parse_seat_layout(layout))
    if publish:
        event.status = EventStatus.PUBLISHED
    db.commit()
    return event


def csrf_from(client: TestClient, path: str) -> str:
    html = client.get(path).text
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, f"no csrf token on {path}"
    return match.group(1)


def login(client: TestClient, email: str, password: str = PASSWORD):
    token = csrf_from(client, "/login")
    return client.post("/login", data={"email": email, "password": password, "csrf_token": token, "next": "/"},
                       follow_redirects=False)
