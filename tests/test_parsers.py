import pytest
import samples

from router import parsers


def test_azure_fired():
    a = parsers.parse_azure(samples.azure())
    assert (a.source, a.status, a.severity) == ("azure", "firing", "critical")
    assert a.title == "vm-high-cpu"
    assert a.resource == "web-01"
    assert "CPU is pegged" in a.description
    assert "Percentage CPU GreaterThan 90 (value: 97.2)" in a.description
    assert a.link.startswith("https://portal.azure.com/")
    assert "%2Fsubscriptions%2F1111" in a.link


def test_azure_resolved_shares_id_with_fired():
    fired = parsers.parse_azure(samples.azure("Fired"))
    resolved = parsers.parse_azure(samples.azure("Resolved"))
    assert resolved.status == "resolved"
    assert resolved.id == fired.id


@pytest.mark.parametrize(
    "sev,expected", [("Sev0", "critical"), ("Sev2", "warning"), ("Sev3", "info"), ("Sev4", "info"), (None, "warning")]
)
def test_azure_severity_mapping(sev, expected):
    assert parsers.parse_azure(samples.azure(severity=sev)).severity == expected


def test_azure_severity_override():
    assert parsers.parse_azure(samples.azure(severity="Sev4"), "critical").severity == "critical"


def test_azure_rejects_other_schemas():
    with pytest.raises(parsers.ParseError):
        parsers.parse_azure({"status": "Activated", "context": {}})


def test_azure_tolerates_sparse_payload():
    a = parsers.parse_azure({"schemaId": "azureMonitorCommonAlertSchema", "data": {"essentials": {}}})
    assert a.title == "Azure Monitor alert" and a.status == "firing"


def test_aws_classic_alarm():
    a = parsers.parse_aws(samples.classic_alarm())
    assert (a.source, a.status, a.severity) == ("aws", "firing", "critical")
    assert a.title == "api 5xx rate"
    assert a.dedup_key == samples.ALARM_ARN
    assert "Threshold Crossed" in a.description
    assert a.resource == "AWS/ApplicationELB/HTTPCode_Target_5XX_Count LoadBalancer=app/api/abc123"
    assert a.link == (
        "https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1#alarmsV2:alarm/api%205xx%20rate"
    )


def test_aws_ok_resolves_and_insufficient_data_is_ignored():
    assert parsers.parse_aws(samples.classic_alarm("OK")).status == "resolved"
    assert parsers.parse_aws(samples.classic_alarm("INSUFFICIENT_DATA")) is None
    assert parsers.parse_aws(samples.eventbridge_alarm("INSUFFICIENT_DATA")) is None


def test_aws_eventbridge_matches_classic_alarm():
    classic = parsers.parse_aws(samples.classic_alarm())
    event = parsers.parse_aws(samples.eventbridge_alarm())
    assert event.id == classic.id  # same alarm via both paths dedups
    assert event.title == classic.title
    assert event.resource == classic.resource
    assert parsers.parse_aws(samples.eventbridge_alarm("OK")).status == "resolved"


def test_aws_severity_precedence():
    assert parsers.parse_aws(samples.classic_alarm(), "warning").severity == "warning"
    marked = samples.classic_alarm(description="Disk filling up. severity=info")
    assert parsers.parse_aws(marked, "critical").severity == "info"
    assert parsers.parse_aws(samples.classic_alarm(description="Sev: Warning")).severity == "warning"


def test_aws_other_event_and_plain_text():
    event = {"id": "evt-1", "detail-type": "AWS Health Event", "source": "aws.health", "detail": {"service": "EC2"}}
    a = parsers.parse_aws(samples.sns(event))
    assert a.title == "AWS Health Event (aws.health)" and a.status == "firing" and "EC2" in a.description

    b = parsers.parse_aws(samples.sns("disk is full", subject="Backup failed"))
    assert b.title == "Backup failed" and b.description == "disk is full"


def test_generic():
    a = parsers.parse_generic({"title": "Nightly job failed", "severity": "CRITICAL", "dedup_key": "nightly"})
    assert (a.source, a.status, a.severity) == ("generic", "firing", "critical")
    r = parsers.parse_generic({"title": "Nightly job failed", "status": "resolved", "dedup_key": "nightly"})
    assert r.id == a.id and r.status == "resolved"


def test_generic_validation():
    with pytest.raises(parsers.ParseError):
        parsers.parse_generic({"description": "no title"})
    with pytest.raises(parsers.ParseError):
        parsers.parse_generic({"title": "x", "status": "exploded"})


def test_long_text_is_truncated():
    a = parsers.parse_generic({"title": "t" * 5000, "description": "d" * 50000})
    assert len(a.title) == 300 and len(a.description) == parsers.MAX_TEXT
