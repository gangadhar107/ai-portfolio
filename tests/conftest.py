"""
Shared fixtures for route tests.
"""

import os

import pytest
from argon2 import PasswordHasher
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient


# Set before anything imports the app, which reads these once.
os.environ.setdefault("SESSION_SECRET_KEY", "testsecretkey12345678901234567890")
os.environ["DASHBOARD_PASSWORD_HASH"] = PasswordHasher(time_cost=1, memory_cost=1024).hash("testpass")
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key")


@pytest.fixture(autouse=True)
def _no_real_database():
    """Fail at once instead of trying to reach a real server."""
    with patch("database.psycopg.connect", side_effect=RuntimeError("no database in tests")):
        yield


@pytest.fixture()
def valid_auth_cookie():
    """A session as given out at login."""
    from security import make_session
    return make_session()


@pytest.fixture()
def invalid_auth_cookie():
    return "invalid_garbage_token_000"


@pytest.fixture()
def client():
    """FastAPI TestClient with all DB/service calls mocked."""
    from main import app
    return TestClient(app, raise_server_exceptions=False)
