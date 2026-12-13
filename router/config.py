"""Runtime configuration, read from app settings (environment variables)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

SEVERITIES = ("critical", "warning", "info")
CHANNELS = ("teams", "email", "push")


def _csv(value: str) -> list[str]:
    return [p.strip() for p in value.split(",") if p.strip()]


def _channels(env: dict, name: str, default: str) -> list[str]:
    return [c for c in _csv(env.get(name, default).lower()) if c in CHANNELS]


@dataclass(frozen=True)
class Config:
    ingest_token: str = ""
    signing_secret: str = ""
    view_token: str = ""  # opens the /api/alerts status page
    public_url: str = ""

    teams_webhook_url: str = ""
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""
    email_connection_string: str = ""
    email_from: str = ""
    email_to: list[str] = field(default_factory=list)

    # Which channels each severity is delivered to.
    channels: dict[str, list[str]] = field(
        default_factory=lambda: {
            "critical": ["teams", "email", "push"],
            "warning": ["teams", "email"],
            "info": ["teams"],
        }
    )
    # Unacknowledged alerts of these severities are re-sent every
    # `repeat_minutes`, at most `max_repeats` times, on `reminder_channels`.
    repeat_severities: list[str] = field(default_factory=lambda: ["critical"])
    reminder_channels: list[str] = field(default_factory=lambda: ["teams", "push"])
    repeat_minutes: int = 10
    max_repeats: int = 6
    # A firing alert that has been open this long is treated as a new incident
    # if it fires again (guards against sources that never send "resolved").
    stale_hours: int = 24

    # Optional allow-list of SNS topic ARNs accepted on /ingest/aws.
    aws_topic_arns: list[str] = field(default_factory=list)

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        env = dict(os.environ if env is None else env)
        public_url = env.get("PUBLIC_URL", "").rstrip("/")
        if not public_url and env.get("WEBSITE_HOSTNAME"):
            public_url = "https://" + env["WEBSITE_HOSTNAME"]
        return cls(
            ingest_token=env.get("INGEST_TOKEN", ""),
            signing_secret=env.get("SIGNING_SECRET", ""),
            view_token=env.get("VIEW_TOKEN", ""),
            public_url=public_url,
            teams_webhook_url=env.get("TEAMS_WEBHOOK_URL", ""),
            ntfy_server=env.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/"),
            ntfy_topic=env.get("NTFY_TOPIC", ""),
            ntfy_token=env.get("NTFY_TOKEN", ""),
            email_connection_string=env.get("EMAIL_CONNECTION_STRING", ""),
            email_from=env.get("EMAIL_FROM", ""),
            email_to=_csv(env.get("EMAIL_TO", "")),
            channels={
                "critical": _channels(env, "CHANNELS_CRITICAL", "teams,email,push"),
                "warning": _channels(env, "CHANNELS_WARNING", "teams,email"),
                "info": _channels(env, "CHANNELS_INFO", "teams"),
            },
            repeat_severities=[
                s for s in _csv(env.get("REPEAT_SEVERITIES", "critical").lower()) if s in SEVERITIES
            ],
            reminder_channels=_channels(env, "REMINDER_CHANNELS", "teams,push"),
            repeat_minutes=int(env.get("REPEAT_MINUTES", "10")),
            max_repeats=int(env.get("MAX_REPEATS", "6")),
            stale_hours=int(env.get("STALE_HOURS", "24")),
            aws_topic_arns=_csv(env.get("AWS_TOPIC_ARNS", "")),
        )
