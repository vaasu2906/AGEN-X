"""Shared pytest fixtures to isolate tests from live external email accounts."""
import pytest


@pytest.fixture(autouse=True)
def _isolate_email_provider(monkeypatch):
    """Default unit/integration tests to local outbox unless a test explicitly sets EMAIL_PROVIDER."""
    monkeypatch.setenv("EMAIL_PROVIDER", "local")
