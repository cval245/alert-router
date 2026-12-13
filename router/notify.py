"""Delivery to Microsoft Teams, email (Azure Communication Services) and ntfy push."""
from __future__ import annotations

import html
import json
import logging
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import core
from .config import Config

log = logging.getLogger("router")

HTTP_TIMEOUT = 8

_STYLE = {
    # kind/severity -> (label, adaptive-card colour, hex colour, ntfy priority, ntfy tag)
    "critical": ("CRITICAL", "Attention", "#c4314b", 5, "rotating_light"),
    "warning": ("WARNING", "Warning", "#b7791f", 4, "warning"),
    "info": ("INFO", "Accent", "#2b6cb0", 3, "information_source"),
    "resolved": ("RESOLVED", "Good", "#2f855a", 2, "white_check_mark"),
    "acked": ("ACKNOWLEDGED", "Good", "#2f855a", 2, "eyes"),
}


def safe_link(url: str) -> str:
    """Only http(s) links are ever rendered; payloads are untrusted input."""
    url = (url or "").strip()
    return url if url.lower().startswith(("https://", "http://")) else ""


def _minutes_since(ts: str, now: datetime) -> int:
    try:
        return max(0, int((now - datetime.fromisoformat(ts)).total_seconds() // 60))
    except (TypeError, ValueError):
        return 0


def _when(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError):
        return ""


def build_message(cfg: Config, ent: dict, kind: str, now: datetime | None = None) -> dict:
    """Channel-neutral content for one notification."""
    now = now or core.utcnow()
    style = _STYLE[kind if kind in ("resolved", "acked") else ent["severity"]]
    label, title = style[0], ent["title"]

    if kind == "reminder":
        reminder_no = int(ent.get("notify_count", 2)) - 1
        mins = _minutes_since(ent["first_seen"], now)
        final = " (final reminder)" if reminder_no >= cfg.max_repeats else ""
        note = f"Reminder {reminder_no}: unacknowledged for {mins} min{final}"
    elif kind == "resolved":
        note = f"Resolved after {_minutes_since(ent['first_seen'], now)} min"
    elif kind == "acked":
        note = f"Acknowledged by {ent.get('acked_by') or 'someone'}"
    else:
        note = ""

    facts = [("Source", ent.get("source", "")), ("Resource", ent.get("resource", ""))]
    facts.append(("Started", _when(ent.get("first_seen", ""))))
    if int(ent.get("count", 1)) > 1:
        facts.append(("Occurrences", str(ent["count"])))

    return {
        "kind": kind,
        "label": label,
        "heading": f"[{label}] {title}",
        "title": title,
        "note": note,
        "body": ent.get("description", ""),
        "facts": [(k, v) for k, v in facts if v],
        "link": safe_link(ent.get("link", "")),
        "ack_url": core.ack_url(cfg, ent["id"]) if kind in ("fired", "reminder") else "",
        "card_color": style[1],
        "hex_color": style[2],
        "priority": style[3],
        "tag": style[4],
    }


# --------------------------------------------------------------------------- Teams


def teams_payload(msg: dict) -> dict:
    body = [
        {
            "type": "TextBlock",
            "text": msg["heading"],
            "weight": "Bolder",
            "size": "Medium",
            "color": msg["card_color"],
            "wrap": True,
        }
    ]
    if msg["note"]:
        body.append({"type": "TextBlock", "text": msg["note"], "weight": "Bolder", "wrap": True})
    if msg["body"] and msg["kind"] != "acked":
        body.append({"type": "TextBlock", "text": msg["body"][:1500], "wrap": True})
    if msg["facts"]:
        body.append({"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in msg["facts"]]})

    actions = []
    if msg["ack_url"]:
        actions.append({"type": "Action.OpenUrl", "title": "Acknowledge", "url": msg["ack_url"]})
    if msg["link"]:
        actions.append({"type": "Action.OpenUrl", "title": "Open in console", "url": msg["link"]})

    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "msteams": {"width": "Full"},
        "body": body,
    }
    if actions:
        card["actions"] = actions
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}
        ],
    }


# --------------------------------------------------------------------------- email


def email_message(cfg: Config, msg: dict) -> dict:
    lines = [msg["heading"]]
    if msg["note"]:
        lines.append(msg["note"])
    if msg["body"]:
        lines += ["", msg["body"]]
    lines.append("")
    lines += [f"{k}: {v}" for k, v in msg["facts"]]
    if msg["ack_url"]:
        lines += ["", f"Acknowledge: {msg['ack_url']}"]
    if msg["link"]:
        lines.append(f"Console: {msg['link']}")

    e = html.escape
    parts = [f'<h2 style="color:{msg["hex_color"]};margin:0 0 8px">{e(msg["heading"])}</h2>']
    if msg["note"]:
        parts.append(f"<p><b>{e(msg['note'])}</b></p>")
    if msg["body"]:
        parts.append(f'<pre style="white-space:pre-wrap;font-family:inherit">{e(msg["body"])}</pre>')
    parts.append(
        "<table>"
        + "".join(f'<tr><td style="padding-right:12px"><b>{e(k)}</b></td><td>{e(v)}</td></tr>' for k, v in msg["facts"])
        + "</table>"
    )
    buttons = []
    if msg["ack_url"]:
        buttons.append(f'<a href="{e(msg["ack_url"])}">Acknowledge</a>')
    if msg["link"]:
        buttons.append(f'<a href="{e(msg["link"])}">Open in console</a>')
    if buttons:
        parts.append("<p>" + " &nbsp;|&nbsp; ".join(buttons) + "</p>")

    return {
        "senderAddress": cfg.email_from,
        "recipients": {"to": [{"address": a} for a in cfg.email_to]},
        "content": {
            "subject": msg["heading"][:200] + (f" - {msg['note']}" if msg["kind"] == "reminder" else ""),
            "plainText": "\n".join(lines),
            "html": '<div style="font-family:Segoe UI,Arial,sans-serif">' + "".join(parts) + "</div>",
        },
    }


# ---------------------------------------------------------------------------- push


def ntfy_payload(cfg: Config, msg: dict) -> dict:
    text = "\n".join(p for p in (msg["note"], msg["body"][:600]) if p) or msg["label"].capitalize()
    payload = {
        "topic": cfg.ntfy_topic,
        "title": msg["heading"][:200],
        "message": text,
        "priority": msg["priority"],
        "tags": [msg["tag"]],
    }
    actions = []
    if msg["ack_url"]:
        payload["click"] = msg["ack_url"]
        # One-tap acknowledge straight from the notification.
        actions.append(
            {"action": "http", "label": "Acknowledge", "url": msg["ack_url"], "method": "POST", "clear": True}
        )
    if msg["link"]:
        actions.append({"action": "view", "label": "Console", "url": msg["link"]})
    if actions:
        payload["actions"] = actions
    return payload


# ----------------------------------------------------------------------- transport


def post_json(url: str, payload: dict, headers: dict | None = None) -> int:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return resp.status


class Notifier:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._email_client = None

    def configured(self, channel: str) -> bool:
        c = self.cfg
        return {
            "teams": bool(c.teams_webhook_url),
            "email": bool(c.email_connection_string and c.email_from and c.email_to),
            "push": bool(c.ntfy_topic),
        }.get(channel, False)

    def channels_for(self, ent: dict, kind: str) -> list[str]:
        channels = [c for c in self.cfg.channels.get(ent["severity"], []) if self.configured(c)]
        if kind == "reminder":
            channels = [c for c in channels if c in self.cfg.reminder_channels]
        elif kind == "acked":
            channels = [c for c in channels if c == "teams"]
        return channels

    def send(self, ent: dict, kind: str) -> dict[str, bool]:
        """Deliver to every applicable channel in parallel. Never raises."""
        channels = self.channels_for(ent, kind)
        if not channels:
            return {}
        msg = build_message(self.cfg, ent, kind)
        with ThreadPoolExecutor(max_workers=len(channels)) as pool:
            results = dict(zip(channels, pool.map(lambda c: self._send_one(c, msg), channels)))
        log.info("alert %s %s -> %s", ent["id"], kind, results)
        return results

    def _send_one(self, channel: str, msg: dict) -> bool:
        try:
            getattr(self, "_" + channel)(msg)
            return True
        except Exception:
            log.exception("delivery to %s failed", channel)
            return False

    def _teams(self, msg: dict) -> None:
        post_json(self.cfg.teams_webhook_url, teams_payload(msg))

    def _push(self, msg: dict) -> None:
        headers = {"Authorization": f"Bearer {self.cfg.ntfy_token}"} if self.cfg.ntfy_token else {}
        post_json(self.cfg.ntfy_server, ntfy_payload(self.cfg, msg), headers)

    def _email(self, msg: dict) -> None:
        if self._email_client is None:
            from azure.communication.email import EmailClient

            self._email_client = EmailClient.from_connection_string(self.cfg.email_connection_string)
        # begin_send returns once the service has accepted the message.
        self._email_client.begin_send(email_message(self.cfg, msg))
