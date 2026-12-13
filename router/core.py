"""The alert lifecycle: fire -> (remind until acknowledged) -> resolve.

Delivery is at-least-once for the first notification: state is written before
anything is sent, and an alert whose first notification never went out is
picked up again by the timer. A duplicate page is better than a missing one.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone

from .config import Config
from .parsers import Alert

log = logging.getLogger("router")

_RETRIES = 6
# How long the ingest path gets to send the first notification before the
# timer assumes it died and sends it itself.
_INGEST_GRACE = timedelta(seconds=90)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


# ------------------------------------------------------------------- signed links


def sign(cfg: Config, purpose: str) -> str:
    return hmac.new(cfg.signing_secret.encode(), purpose.encode(), hashlib.sha256).hexdigest()[:32]


def verify(cfg: Config, purpose: str, token: str) -> bool:
    if not cfg.signing_secret:
        return False
    return hmac.compare_digest(sign(cfg, purpose).encode(), (token or "").encode())


def ack_url(cfg: Config, alert_id: str) -> str:
    return f"{cfg.public_url}/api/ack/{alert_id}?t={sign(cfg, 'ack:' + alert_id)}"


# ---------------------------------------------------------------------- lifecycle


def _new_entity(alert: Alert, now: datetime) -> dict:
    ts = now.isoformat()
    return {
        "id": alert.id,
        "source": alert.source,
        "dedup_key": alert.dedup_key[:1000],
        "status": "firing",
        "severity": alert.severity,
        "title": alert.title,
        "description": alert.description,
        "resource": alert.resource,
        "link": alert.link,
        "first_seen": ts,
        "last_seen": ts,
        "last_notified": "",
        "notify_count": 0,
        "count": 1,
        "acked_by": "",
        "acked_at": "",
        "resolved_at": "",
    }


def _deliver_first(ent: dict, store, cfg: Config, notifier, now: datetime) -> bool:
    """Send the first notification and record that it went out."""
    results = notifier.send(ent, "fired")
    if results and not any(results.values()):
        log.error("alert %s: every channel failed, the timer will retry", ent["id"])
        return False
    for _ in range(_RETRIES):
        cur = store.get(ent["id"])
        if cur is None or cur["notify_count"] > 0 or cur["first_seen"] != ent["first_seen"]:
            return True
        cur["notify_count"] = 1
        cur["last_notified"] = now.isoformat()
        if store.replace(cur):
            return True
    return True


def handle_alert(alert: Alert, store, cfg: Config, notifier, now: datetime | None = None) -> str:
    """Apply one incoming alert. Returns fired | duplicate | resolved | ignored."""
    now = now or utcnow()
    for _ in range(_RETRIES):
        cur = store.get(alert.id)

        if alert.status == "resolved":
            if cur is None or cur["status"] == "resolved":
                return "ignored"
            was_notified = cur["notify_count"] > 0
            cur["status"] = "resolved"
            cur["resolved_at"] = now.isoformat()
            if not store.replace(cur):
                continue
            store.log(now, "resolved", cur)
            if was_notified:
                notifier.send(cur, "resolved")
            return "resolved"

        if cur is not None and cur["status"] in ("firing", "acked"):
            stale = now - _parse(cur["first_seen"]) > timedelta(hours=cfg.stale_hours)
            if not stale:
                cur["count"] = int(cur.get("count", 1)) + 1
                cur["last_seen"] = now.isoformat()
                if store.replace(cur):
                    return "duplicate"
                continue

        ent = _new_entity(alert, now)
        if cur is None:
            written = store.create(ent)
        else:
            ent["_etag"] = cur["_etag"]
            written = store.replace(ent)
        if not written:
            continue
        store.log(now, "fired", ent)
        _deliver_first(ent, store, cfg, notifier, now)
        return "fired"

    raise RuntimeError(f"could not update state for alert {alert.id}")


def acknowledge(alert_id: str, by: str, store, cfg: Config, notifier, now: datetime | None = None):
    """Returns (outcome, entity). outcome: acked | already_acked | resolved | not_found."""
    now = now or utcnow()
    for _ in range(_RETRIES):
        cur = store.get(alert_id)
        if cur is None:
            return "not_found", None
        if cur["status"] == "acked":
            return "already_acked", cur
        if cur["status"] == "resolved":
            return "resolved", cur
        cur["status"] = "acked"
        cur["acked_by"] = (by or "someone").strip()[:80]
        cur["acked_at"] = now.isoformat()
        if not store.replace(cur):
            continue
        store.log(now, "acked", cur, cur["acked_by"])
        notifier.send(cur, "acked")
        return "acked", cur
    raise RuntimeError(f"could not acknowledge alert {alert_id}")


def tick(store, cfg: Config, notifier, now: datetime | None = None) -> int:
    """Timer entry point: heartbeat, retry unsent alerts, send reminders."""
    now = now or utcnow()
    store.set_tick(now)
    sent = 0
    for ent in store.list_by_status("firing"):
        try:
            n = int(ent.get("notify_count", 0))
            if n == 0:
                if now - _parse(ent["first_seen"]) >= _INGEST_GRACE:
                    sent += _deliver_first(ent, store, cfg, notifier, now)
                continue
            if ent["severity"] not in cfg.repeat_severities or n > cfg.max_repeats:
                continue
            if now - _parse(ent["last_notified"]) < timedelta(minutes=cfg.repeat_minutes):
                continue
            # Claim the reminder before sending so it can never go out twice.
            ent["notify_count"] = n + 1
            ent["last_notified"] = now.isoformat()
            if not store.replace(ent):
                continue
            notifier.send(ent, "reminder")
            store.log(now, "reminder", ent, f"#{n}")
            sent += 1
        except Exception:  # one bad row must not block the others
            log.exception("tick failed for alert %s", ent.get("id"))
    return sent
