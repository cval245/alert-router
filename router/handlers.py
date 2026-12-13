"""HTTP and timer handlers. `function_app.py` only binds these to triggers."""
from __future__ import annotations

import hmac
import html
import json
import logging
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import azure.functions as func

from . import core, parsers
from .config import Config
from .notify import Notifier, safe_link
from .store import TableStore

log = logging.getLogger("router")

_SNS_HOST = re.compile(r"sns\.[a-z0-9-]+\.amazonaws\.com(\.cn)?")
_ID = re.compile(r"[0-9a-f]{32}")
# /health reports stale when the timer has not run for this long.
_TICK_MAX_AGE = timedelta(minutes=5)

_state: dict = {}


def deps():
    """Config, store and notifier, built once per worker process."""
    if not _state:
        cfg = Config.from_env()
        _state.update(cfg=cfg, store=TableStore(os.environ["ALERTS_STORAGE"]), notifier=Notifier(cfg))
    return _state["cfg"], _state["store"], _state["notifier"]


def _text(body: str, status: int = 200) -> func.HttpResponse:
    return func.HttpResponse(body, status_code=status, mimetype="text/plain")


def _page(title: str, inner: str, status: int = 200) -> func.HttpResponse:
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>
body{{font-family:Segoe UI,system-ui,sans-serif;margin:0;padding:24px 16px;background:#f5f5f5;color:#1b1b1b}}
main{{max-width:960px;margin:0 auto}} h1{{font-size:20px}} h2{{font-size:16px;margin-top:28px}}
.card{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:20px}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:14px}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid #e5e5e5;vertical-align:top}}
input,button{{font:inherit;padding:10px 12px;border-radius:6px;border:1px solid #999}}
button{{background:#0f6cbd;color:#fff;border-color:#0f6cbd;cursor:pointer}}
.critical{{color:#c4314b;font-weight:600}} .warning{{color:#b7791f;font-weight:600}} .muted{{color:#666}}
.scroll{{overflow-x:auto}}
@media (prefers-color-scheme:dark){{body{{background:#1b1b1b;color:#eee}}.card,table{{background:#262626}}
.card{{border-color:#444}}th,td{{border-color:#3a3a3a}}.muted{{color:#aaa}}a{{color:#6cb8f6}}}}
</style></head><body><main>{inner}</main></body></html>"""
    return func.HttpResponse(doc, status_code=status, mimetype="text/html")


def _token_ok(given: str | None, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest((given or "").encode(), expected.encode())


# -------------------------------------------------------------------------- ingest


def _confirm_sns(url: str) -> None:
    u = urlparse(url or "")
    if u.scheme != "https" or not _SNS_HOST.fullmatch(u.hostname or ""):
        raise ValueError("SubscribeURL is not an SNS endpoint")
    with urllib.request.urlopen(url, timeout=10):
        pass


def ingest(req: func.HttpRequest) -> func.HttpResponse:
    cfg, store, notifier = deps()
    if not _token_ok(req.params.get("token"), cfg.ingest_token):
        return _text("unauthorized", 401)

    source = (req.route_params.get("source") or "").lower()
    if source not in ("aws", "azure", "generic"):
        return _text("unknown source", 404)
    severity = parsers.clean_severity(req.params.get("severity"))

    try:
        payload = json.loads(req.get_body() or b"null")
    except ValueError:
        return _text("body is not JSON", 400)
    if not isinstance(payload, dict):
        return _text("body must be a JSON object", 400)

    try:
        if source == "aws":
            if cfg.aws_topic_arns and payload.get("TopicArn") not in cfg.aws_topic_arns:
                return _text("topic not allowed", 403)
            kind = payload.get("Type")
            if kind == "SubscriptionConfirmation":
                _confirm_sns(payload.get("SubscribeURL"))
                log.info("confirmed SNS subscription for %s", payload.get("TopicArn"))
                return _text("subscription confirmed")
            if kind != "Notification":
                return _text("ignored")
            alert = parsers.parse_aws(payload, severity)
        elif source == "azure":
            alert = parsers.parse_azure(payload, severity)
        else:
            alert = parsers.parse_generic(payload, severity)
    except ValueError as exc:
        log.warning("rejected %s payload: %s", source, exc)
        return _text(str(exc), 400)

    if alert is None:
        return _text("ignored")
    # An exception here returns 500, which makes SNS / Azure Monitor retry.
    outcome = core.handle_alert(alert, store, cfg, notifier)
    log.info("ingest %s %s [%s] %r -> %s", source, alert.status, alert.severity, alert.title, outcome)
    return _text(outcome)


# ----------------------------------------------------------------------------- ack


def ack(req: func.HttpRequest) -> func.HttpResponse:
    cfg, store, notifier = deps()
    alert_id = req.route_params.get("id") or ""
    if not _ID.fullmatch(alert_id) or not core.verify(cfg, "ack:" + alert_id, req.params.get("t")):
        return _page("Invalid link", '<div class="card"><h1>This link is not valid.</h1></div>', 403)

    e = html.escape
    if req.method == "GET":
        # GET never changes state: mail scanners and link previews fetch links.
        ent = store.get(alert_id)
        if ent is None:
            return _page("Not found", '<div class="card"><h1>Alert not found.</h1></div>', 404)
        if ent["status"] != "firing":
            who = f" by {e(ent['acked_by'])}" if ent["status"] == "acked" and ent.get("acked_by") else ""
            return _page(
                ent["title"],
                f'<div class="card"><h1>{e(ent["title"])}</h1><p>Already {e(ent["status"])}{who}.</p></div>',
            )
        return _page(
            "Acknowledge alert",
            f"""<div class="card"><h1>{e(ent["title"])}</h1>
<p class="muted">{e(ent.get("resource", ""))}</p>
<form method="post"><p><input id="by" name="by" placeholder="Your name" maxlength="80" autofocus></p>
<p><button type="submit">Acknowledge</button></p></form></div>
<script>try{{var f=document.getElementById('by');f.value=localStorage.getItem('ackName')||'';
document.forms[0].addEventListener('submit',function(){{localStorage.setItem('ackName',f.value)}})}}catch(e){{}}</script>""",
        )

    form = parse_qs((req.get_body() or b"").decode("utf-8", "replace"))
    by = (form.get("by") or [""])[0].strip() or "push notification"
    outcome, ent = core.acknowledge(alert_id, by, store, cfg, notifier)
    if ent is None:
        return _page("Not found", '<div class="card"><h1>Alert not found.</h1></div>', 404)
    log.info("ack %s by %r -> %s", alert_id, by, outcome)
    text = {
        "acked": "Acknowledged. Reminders have stopped.",
        "already_acked": f"Already acknowledged by {ent.get('acked_by') or 'someone'}.",
        "resolved": "This alert has already resolved.",
    }[outcome]
    return _page(ent["title"], f'<div class="card"><h1>{e(ent["title"])}</h1><p>{e(text)}</p></div>')


# --------------------------------------------------------------------- status page


def _short(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


def alerts(req: func.HttpRequest) -> func.HttpResponse:
    cfg, store, _ = deps()
    if not _token_ok(req.params.get("t"), cfg.view_token):
        return _text("unauthorized", 401)
    e = html.escape

    rows = []
    for a in sorted(store.list_by_status("firing", "acked"), key=lambda a: a["first_seen"], reverse=True):
        link = safe_link(a.get("link", ""))
        title = f'<a href="{e(link)}">{e(a["title"])}</a>' if link else e(a["title"])
        if a["status"] == "firing":
            state = f'<a href="{e(core.ack_url(cfg, a["id"]))}">acknowledge</a>'
        else:
            state = f"acked by {e(a.get('acked_by', ''))}"
        rows.append(
            f'<tr><td class="{e(a["severity"])}">{e(a["severity"])}</td><td>{title}'
            f'<div class="muted">{e(a.get("resource", ""))}</div></td><td>{e(a["source"])}</td>'
            f"<td>{_short(a['first_seen'])}</td><td>{state}</td></tr>"
        )
    open_table = (
        '<div class="scroll"><table><tr><th>Severity</th><th>Alert</th><th>Source</th><th>Since (UTC)</th>'
        f"<th>State</th></tr>{''.join(rows)}</table></div>"
        if rows
        else '<p class="muted">Nothing is firing.</p>'
    )
    history = "".join(
        f"<tr><td>{_short(h.get('at', ''))}</td><td>{e(str(h.get('event', '')))}</td>"
        f'<td class="{e(str(h.get("severity", "")))}">{e(str(h.get("severity", "")))}</td>'
        f"<td>{e(str(h.get('title', '')))}</td><td>{e(str(h.get('detail', '')))}</td></tr>"
        for h in store.recent_log(100)
    )
    return _page(
        "Alerts",
        f"<h1>Open alerts</h1>{open_table}<h2>Recent activity</h2>"
        '<div class="scroll"><table><tr><th>When (UTC)</th><th>Event</th><th>Severity</th><th>Alert</th>'
        f"<th>Detail</th></tr>{history}</table></div>",
    )


# ------------------------------------------------------------------ health + timer

_health_cache = {"at": 0.0, "ok": False}


def health(req: func.HttpRequest) -> func.HttpResponse:
    """`router-ok` only while storage is reachable and the timer is running.

    Polled by the dead-man's switch in the other cloud; cached briefly because
    Route 53 checks from several locations at once.
    """
    if time.monotonic() - _health_cache["at"] > 20:
        ok = False
        try:
            _, store, _ = deps()
            last = store.get_tick()
            ok = bool(last) and core.utcnow() - datetime.fromisoformat(last) < _TICK_MAX_AGE
        except Exception:
            log.exception("health check failed")
        _health_cache.update(at=time.monotonic(), ok=ok)
    return _text("router-ok") if _health_cache["ok"] else _text("router-stale", 503)


def tick() -> None:
    cfg, store, notifier = deps()
    sent = core.tick(store, cfg, notifier)
    if sent:
        log.info("tick sent %d notification(s)", sent)
