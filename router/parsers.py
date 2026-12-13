"""Turn AWS, Azure and generic webhook payloads into a normalised Alert."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from urllib.parse import quote

from .config import SEVERITIES

MAX_TEXT = 3000


class ParseError(ValueError):
    """The payload is not something this endpoint understands."""


@dataclass
class Alert:
    source: str  # "aws" | "azure" | "generic" (or a caller-supplied name)
    dedup_key: str  # stable for the lifetime of one problem
    status: str  # "firing" | "resolved"
    severity: str  # "critical" | "warning" | "info"
    title: str
    description: str = ""
    resource: str = ""
    link: str = ""

    @property
    def id(self) -> str:
        return hashlib.sha256(f"{self.source}:{self.dedup_key}".encode()).hexdigest()[:32]


def _text(value, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    s = value if isinstance(value, str) else json.dumps(value, default=str)
    s = s.strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def clean_severity(value) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in SEVERITIES else None


# --------------------------------------------------------------------------- Azure

_AZURE_SEVERITY = {"Sev0": "critical", "Sev1": "critical", "Sev2": "warning", "Sev3": "info", "Sev4": "info"}


def _azure_condition(ctx: dict) -> str:
    cond = ctx.get("condition")
    if not isinstance(cond, dict):
        return ""
    lines = []
    for c in cond.get("allOf") or []:
        if not isinstance(c, dict):
            continue
        name = c.get("metricName") or c.get("metricMeasureColumn") or c.get("searchQuery")
        if not name:
            continue
        line = f"{_text(name, 300)} {c.get('operator', '')} {c.get('threshold', '')}".strip()
        if c.get("metricValue") is not None:
            line += f" (value: {c['metricValue']})"
        lines.append(line)
    return "\n".join(lines)


def parse_azure(payload: dict, severity_override: str | None = None) -> Alert:
    """Azure Monitor action-group webhook using the common alert schema."""
    if payload.get("schemaId") != "azureMonitorCommonAlertSchema":
        raise ParseError("expected the Azure Monitor common alert schema (enable it on the action group)")
    data = payload.get("data") or {}
    ess = data.get("essentials") or {}
    ctx = data.get("alertContext") or {}

    targets = [t for t in ess.get("alertTargetIDs") or [] if isinstance(t, str)]
    items = [i for i in ess.get("configurationItems") or [] if isinstance(i, str)]
    rule = _text(ess.get("alertRule"), 300) or "Azure Monitor alert"
    alert_id = ess.get("alertId") or ""
    key = alert_id or ess.get("originAlertId") or f"{rule}|{'|'.join(targets)}"

    link = ess.get("investigationLink") or ""
    if not link and alert_id:
        link = (
            "https://portal.azure.com/#blade/Microsoft_Azure_Monitoring/AlertDetailsTemplateBlade/alertId/"
            + quote(alert_id, safe="")
        )

    description = "\n".join(p for p in (_text(ess.get("description")), _azure_condition(ctx)) if p)
    return Alert(
        source="azure",
        dedup_key=str(key),
        status="resolved" if ess.get("monitorCondition") == "Resolved" else "firing",
        severity=severity_override or _AZURE_SEVERITY.get(ess.get("severity"), "warning"),
        title=rule,
        description=_text(description),
        resource=_text(", ".join(items) or ", ".join(t.rsplit("/", 1)[-1] for t in targets), 500),
        link=link,
    )


# ----------------------------------------------------------------------------- AWS

_SEV_MARK = re.compile(r"\bsev(?:erity)?\s*[:=]\s*(critical|warning|info)\b", re.I)
_CW_STATE = {"ALARM": "firing", "OK": "resolved"}


def _aws_severity(description: str, default: str | None) -> str:
    """`severity=warning` in the alarm description wins, then the URL default."""
    m = _SEV_MARK.search(description or "")
    return m.group(1).lower() if m else (default or "critical")


def _alarm_link(arn: str, name: str) -> str:
    parts = arn.split(":")
    if len(parts) < 6 or not parts[3]:
        return ""
    region = parts[3]
    return (
        f"https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}"
        f"#alarmsV2:alarm/{quote(name, safe='')}"
    )


def _dims(pairs) -> str:
    return ", ".join(f"{k}={v}" for k, v in pairs if k)


def _classic_alarm(msg: dict, default_sev: str | None) -> Alert | None:
    status = _CW_STATE.get(msg.get("NewStateValue"))
    if status is None:  # INSUFFICIENT_DATA is neither a page nor an all-clear
        return None
    name = _text(msg.get("AlarmName"), 300)
    arn = msg.get("AlarmArn") or f"{msg.get('AWSAccountId')}:{msg.get('Region')}:{name}"
    desc = _text(msg.get("AlarmDescription"))
    trig = msg.get("Trigger") if isinstance(msg.get("Trigger"), dict) else {}
    dims = _dims(
        (d.get("name"), d.get("value")) for d in trig.get("Dimensions") or [] if isinstance(d, dict)
    )
    metric = "/".join(p for p in (trig.get("Namespace"), trig.get("MetricName")) if p)
    return Alert(
        source="aws",
        dedup_key=arn,
        status=status,
        severity=_aws_severity(desc, default_sev),
        title=name,
        description=_text("\n".join(p for p in (desc, _text(msg.get("NewStateReason"))) if p)),
        resource=_text(" ".join(p for p in (metric, dims) if p), 500),
        link=_alarm_link(arn, name),
    )


def _eventbridge_alarm(msg: dict, default_sev: str | None) -> Alert | None:
    detail = msg.get("detail") or {}
    state = detail.get("state") or {}
    status = _CW_STATE.get(state.get("value"))
    if status is None:
        return None
    name = _text(detail.get("alarmName"), 300)
    resources = msg.get("resources") or []
    arn = resources[0] if resources else f"{msg.get('account')}:{msg.get('region')}:{name}"
    conf = detail.get("configuration") or {}
    desc = _text(conf.get("description"))
    resource = ""
    for m in conf.get("metrics") or []:
        metric = ((m or {}).get("metricStat") or {}).get("metric") or {}
        if metric:
            head = "/".join(p for p in (metric.get("namespace"), metric.get("name")) if p)
            resource = " ".join(p for p in (head, _dims((metric.get("dimensions") or {}).items())) if p)
            break
    return Alert(
        source="aws",
        dedup_key=arn,
        status=status,
        severity=_aws_severity(desc, default_sev),
        title=name,
        description=_text("\n".join(p for p in (desc, _text(state.get("reason"))) if p)),
        resource=_text(resource, 500),
        link=_alarm_link(arn, name),
    )


def parse_aws(envelope: dict, default_severity: str | None = None) -> Alert | None:
    """An SNS `Notification` envelope. Returns None for events to ignore.

    Understands CloudWatch alarm actions, EventBridge "CloudWatch Alarm State
    Change" events, any other EventBridge event, and plain-text messages.
    """
    raw = envelope.get("Message", "")
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        msg = None

    if isinstance(msg, dict):
        if "AlarmName" in msg and "NewStateValue" in msg:
            return _classic_alarm(msg, default_severity)
        if msg.get("detail-type") == "CloudWatch Alarm State Change":
            return _eventbridge_alarm(msg, default_severity)
        if "detail-type" in msg:
            return Alert(
                source="aws",
                dedup_key=str(msg.get("id") or envelope.get("MessageId") or raw),
                status="firing",
                severity=default_severity or "critical",
                title=_text(f"{msg['detail-type']} ({msg.get('source', 'aws')})", 300),
                description=_text(msg.get("detail")),
                resource=_text(", ".join(str(r) for r in msg.get("resources") or []), 500),
            )

    subject = _text(envelope.get("Subject"), 300)
    return Alert(
        source="aws",
        dedup_key=str(envelope.get("MessageId") or subject or raw),
        status="firing",
        severity=default_severity or "critical",
        title=subject or "SNS notification",
        description=_text(raw),
        resource=_text(envelope.get("TopicArn"), 500),
    )


# ------------------------------------------------------------------------- generic


def parse_generic(payload: dict, severity_override: str | None = None) -> Alert:
    """Anything else: {"title": ..., "status": "firing"|"resolved", ...}."""
    title = _text(payload.get("title"), 300)
    if not title:
        raise ParseError('"title" is required')
    status = str(payload.get("status") or "firing").lower()
    if status not in ("firing", "resolved"):
        raise ParseError('"status" must be "firing" or "resolved"')
    return Alert(
        source=_text(payload.get("source"), 40) or "generic",
        dedup_key=str(payload.get("dedup_key") or title),
        status=status,
        severity=severity_override or clean_severity(payload.get("severity")) or "warning",
        title=title,
        description=_text(payload.get("description")),
        resource=_text(payload.get("resource"), 500),
        link=_text(payload.get("link"), 1000),
    )
