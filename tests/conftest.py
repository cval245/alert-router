import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from router.config import Config  # noqa: E402
from router.store import MemoryStore  # noqa: E402

T0 = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


class FakeNotifier:
    """Records sends; `ok=False` simulates every channel failing."""

    def __init__(self, ok: bool = True):
        self.ok = ok
        self.sent: list[tuple[str, str]] = []

    def send(self, ent, kind):
        self.sent.append((kind, ent["title"]))
        return {"teams": self.ok}

    def kinds(self):
        return [k for k, _ in self.sent]


@pytest.fixture
def cfg():
    return Config(
        ingest_token="ingest-token",
        signing_secret="signing-secret",
        view_token="view-token",
        public_url="https://router.example",
        teams_webhook_url="https://teams.example/hook",
        ntfy_topic="alerts-topic",
        email_connection_string="endpoint=https://acs.example/;accesskey=abc",
        email_from="DoNotReply@example.azurecomm.net",
        email_to=["ops@example.com"],
    )


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def notifier():
    return FakeNotifier()
