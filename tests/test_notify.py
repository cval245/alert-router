from dataclasses import replace

from conftest import T0

from router import notify
from router.core import _new_entity
from router.parsers import Alert


def entity(severity="critical", link="https://console.example/alarm", **extra):
    a = Alert(
        source="aws", dedup_key="k", status="firing", severity=severity, title="db <down>",
        description="connections refused", resource="db-01", link=link,
    )
    ent = _new_entity(a, T0)
    ent.update(extra)
    return ent


def test_teams_card_for_fired_alert(cfg):
    payload = notify.teams_payload(notify.build_message(cfg, entity(), "fired"))
    att = payload["attachments"][0]
    assert payload["type"] == "message"
    assert att["contentType"] == "application/vnd.microsoft.card.adaptive"
    card = att["content"]
    assert card["type"] == "AdaptiveCard"
    assert card["body"][0]["text"] == "[CRITICAL] db <down>"
    titles = [a["title"] for a in card["actions"]]
    assert titles == ["Acknowledge", "Open in console"]
    assert card["actions"][0]["url"].startswith("https://router.example/api/ack/")


def test_resolved_and_acked_have_no_ack_button(cfg):
    for kind in ("resolved", "acked"):
        msg = notify.build_message(cfg, entity(acked_by="Sam"), kind)
        assert msg["ack_url"] == ""
        actions = notify.teams_payload(msg)["attachments"][0]["content"].get("actions", [])
        assert [a["title"] for a in actions] == ["Open in console"]
    assert notify.build_message(cfg, entity(acked_by="Sam"), "acked")["note"] == "Acknowledged by Sam"


def test_untrusted_links_are_dropped(cfg):
    msg = notify.build_message(cfg, entity(link="javascript:alert(1)"), "fired")
    assert msg["link"] == ""
    assert "javascript" not in str(notify.teams_payload(msg))
    assert "javascript" not in notify.email_message(cfg, msg)["content"]["html"]


def test_reminder_wording(cfg):
    cfg = replace(cfg, max_repeats=3)
    msg = notify.build_message(cfg, entity(notify_count=3), "reminder", T0.replace(minute=20))
    assert msg["note"] == "Reminder 2: unacknowledged for 20 min"
    final = notify.build_message(cfg, entity(notify_count=4), "reminder", T0.replace(minute=30))
    assert final["note"].endswith("(final reminder)")


def test_email_escapes_html(cfg):
    mail = notify.email_message(cfg, notify.build_message(cfg, entity(), "fired"))
    assert mail["senderAddress"] == cfg.email_from
    assert mail["recipients"]["to"] == [{"address": "ops@example.com"}]
    assert mail["content"]["subject"] == "[CRITICAL] db <down>"
    assert "db &lt;down&gt;" in mail["content"]["html"] and "<down>" not in mail["content"]["html"]
    assert "Acknowledge: https://router.example/api/ack/" in mail["content"]["plainText"]


def test_ntfy_payload(cfg):
    p = notify.ntfy_payload(cfg, notify.build_message(cfg, entity(), "fired"))
    assert p["topic"] == "alerts-topic" and p["priority"] == 5 and p["tags"] == ["rotating_light"]
    ack = p["actions"][0]
    assert ack["action"] == "http" and ack["method"] == "POST" and ack["url"] == p["click"]
    resolved = notify.ntfy_payload(cfg, notify.build_message(cfg, entity(), "resolved"))
    assert resolved["priority"] == 2 and "click" not in resolved


class Recorder:
    def __init__(self, fail=()):
        self.fail, self.calls = fail, []

    def patch(self, n, monkeypatch):
        for ch in ("teams", "email", "push"):
            monkeypatch.setattr(n, "_" + ch, lambda msg, ch=ch: self._call(ch))

    def _call(self, ch):
        self.calls.append(ch)
        if ch in self.fail:
            raise OSError("boom")


def test_routing_by_severity_and_kind(cfg, monkeypatch):
    n, rec = notify.Notifier(cfg), Recorder()
    rec.patch(n, monkeypatch)
    assert n.send(entity("critical"), "fired") == {"teams": True, "email": True, "push": True}
    assert n.send(entity("warning"), "fired") == {"teams": True, "email": True}
    assert n.send(entity("info"), "fired") == {"teams": True}
    assert n.send(entity("critical"), "reminder") == {"teams": True, "push": True}
    assert n.send(entity("critical"), "acked") == {"teams": True}
    assert n.send(entity("critical"), "resolved") == {"teams": True, "email": True, "push": True}


def test_one_failing_channel_does_not_block_the_others(cfg, monkeypatch):
    n, rec = notify.Notifier(cfg), Recorder(fail=("teams",))
    rec.patch(n, monkeypatch)
    assert n.send(entity(), "fired") == {"teams": False, "email": True, "push": True}
    assert sorted(rec.calls) == ["email", "push", "teams"]


def test_unconfigured_channels_are_skipped(cfg, monkeypatch):
    n, rec = notify.Notifier(replace(cfg, ntfy_topic="", email_to=[])), Recorder()
    rec.patch(n, monkeypatch)
    assert n.send(entity(), "fired") == {"teams": True}
    bare = notify.Notifier(replace(cfg, teams_webhook_url="", ntfy_topic="", email_to=[]))
    assert bare.send(entity(), "fired") == {}


def test_push_and_teams_requests(cfg, monkeypatch):
    posts = []
    monkeypatch.setattr(notify, "post_json", lambda url, payload, headers=None: posts.append((url, payload, headers)))
    n = notify.Notifier(replace(cfg, ntfy_token="tk", email_to=[]))
    assert n.send(entity(), "fired") == {"teams": True, "push": True}
    by_url = {url: (payload, headers) for url, payload, headers in posts}
    assert by_url["https://ntfy.sh"][0]["topic"] == "alerts-topic"
    assert by_url["https://ntfy.sh"][1] == {"Authorization": "Bearer tk"}
    assert by_url["https://teams.example/hook"][0]["type"] == "message"
