from dataclasses import replace
from datetime import timedelta

from conftest import T0, FakeNotifier

from router import core
from router.parsers import Alert


def alert(status="firing", severity="critical", key="k1"):
    return Alert(source="aws", dedup_key=key, status=status, severity=severity, title="db down")


def mins(n):
    return T0 + timedelta(minutes=n)


def test_fire_dedup_resolve_refire(store, cfg, notifier):
    assert core.handle_alert(alert(), store, cfg, notifier, T0) == "fired"
    assert core.handle_alert(alert(), store, cfg, notifier, mins(1)) == "duplicate"
    assert core.handle_alert(alert(), store, cfg, notifier, mins(2)) == "duplicate"
    assert notifier.kinds() == ["fired"]

    ent = store.get(alert().id)
    assert ent["count"] == 3 and ent["notify_count"] == 1 and ent["status"] == "firing"

    assert core.handle_alert(alert("resolved"), store, cfg, notifier, mins(3)) == "resolved"
    assert core.handle_alert(alert("resolved"), store, cfg, notifier, mins(4)) == "ignored"
    assert notifier.kinds() == ["fired", "resolved"]

    assert core.handle_alert(alert(), store, cfg, notifier, mins(5)) == "fired"
    ent = store.get(alert().id)
    assert ent["count"] == 1 and ent["first_seen"] == mins(5).isoformat()
    assert [h["event"] for h in store.recent_log()] == ["fired", "resolved", "fired"]


def test_resolve_for_unknown_alert_is_ignored(store, cfg, notifier):
    assert core.handle_alert(alert("resolved"), store, cfg, notifier, T0) == "ignored"
    assert notifier.sent == []


def test_reminders_until_max_repeats(store, cfg, notifier):
    cfg = replace(cfg, repeat_minutes=10, max_repeats=3)
    core.handle_alert(alert(), store, cfg, notifier, T0)

    assert core.tick(store, cfg, notifier, mins(5)) == 0
    assert core.tick(store, cfg, notifier, mins(10)) == 1
    assert core.tick(store, cfg, notifier, mins(11)) == 0
    assert core.tick(store, cfg, notifier, mins(20)) == 1
    assert core.tick(store, cfg, notifier, mins(30)) == 1
    # max_repeats reached: no more reminders, ever
    assert core.tick(store, cfg, notifier, mins(40)) == 0
    assert core.tick(store, cfg, notifier, mins(400)) == 0
    assert notifier.kinds() == ["fired", "reminder", "reminder", "reminder"]


def test_warning_alerts_are_not_repeated(store, cfg, notifier):
    core.handle_alert(alert(severity="warning"), store, cfg, notifier, T0)
    assert core.tick(store, cfg, notifier, mins(60)) == 0
    assert notifier.kinds() == ["fired"]


def test_ack_stops_reminders(store, cfg, notifier):
    a = alert()
    core.handle_alert(a, store, cfg, notifier, T0)
    outcome, ent = core.acknowledge(a.id, "  Sam  ", store, cfg, notifier, mins(2))
    assert outcome == "acked" and ent["acked_by"] == "Sam"
    assert core.tick(store, cfg, notifier, mins(30)) == 0
    assert core.acknowledge(a.id, "Alex", store, cfg, notifier, mins(31))[0] == "already_acked"
    assert store.get(a.id)["acked_by"] == "Sam"
    # still deduplicated while acknowledged
    assert core.handle_alert(a, store, cfg, notifier, mins(32)) == "duplicate"
    assert notifier.kinds() == ["fired", "acked"]

    core.handle_alert(alert("resolved"), store, cfg, notifier, mins(40))
    assert core.acknowledge(a.id, "Alex", store, cfg, notifier, mins(41))[0] == "resolved"
    assert core.acknowledge("0" * 32, "Alex", store, cfg, notifier, mins(41)) == ("not_found", None)


def test_failed_first_delivery_is_retried_by_the_timer(store, cfg):
    down = FakeNotifier(ok=False)
    a = alert()
    assert core.handle_alert(a, store, cfg, down, T0) == "fired"
    assert store.get(a.id)["notify_count"] == 0

    # within the grace period the ingest call may still be sending
    assert core.tick(store, cfg, down, T0 + timedelta(seconds=30)) == 0
    assert down.kinds() == ["fired"]
    # still failing: keeps trying every tick
    assert core.tick(store, cfg, down, mins(2)) == 0
    assert down.kinds() == ["fired", "fired"]

    up = FakeNotifier()
    assert core.tick(store, cfg, up, mins(3)) == 1
    assert up.kinds() == ["fired"]
    ent = store.get(a.id)
    assert ent["notify_count"] == 1 and ent["last_notified"] == mins(3).isoformat()
    # and now it is on the normal reminder schedule
    assert core.tick(store, cfg, up, mins(4)) == 0
    assert core.tick(store, cfg, up, mins(13)) == 1


def test_resolve_before_any_notification_is_silent(store, cfg):
    down = FakeNotifier(ok=False)
    core.handle_alert(alert(), store, cfg, down, T0)
    quiet = FakeNotifier()
    assert core.handle_alert(alert("resolved"), store, cfg, quiet, mins(1)) == "resolved"
    assert quiet.sent == []


def test_no_channels_configured_counts_as_delivered(store, cfg):
    class NoChannels(FakeNotifier):
        def send(self, ent, kind):
            self.sent.append((kind, ent["title"]))
            return {}

    n = NoChannels()
    core.handle_alert(alert(severity="info"), store, cfg, n, T0)
    assert store.get(alert().id)["notify_count"] == 1
    assert core.tick(store, cfg, n, mins(5)) == 0
    assert n.kinds() == ["fired"]


def test_stale_open_alert_refires_as_new_incident(store, cfg, notifier):
    a = alert()
    core.handle_alert(a, store, cfg, notifier, T0)
    core.acknowledge(a.id, "Sam", store, cfg, notifier, mins(1))
    assert core.handle_alert(a, store, cfg, notifier, T0 + timedelta(hours=23)) == "duplicate"
    assert core.handle_alert(a, store, cfg, notifier, T0 + timedelta(hours=25)) == "fired"
    ent = store.get(a.id)
    assert ent["status"] == "firing" and ent["acked_by"] == "" and ent["count"] == 1


def test_concurrent_writer_is_retried(store, cfg, notifier):
    a = alert()
    core.handle_alert(a, store, cfg, notifier, T0)
    real_get, calls = store.get, {"n": 0}

    def racing_get(alert_id):
        ent = real_get(alert_id)
        calls["n"] += 1
        if calls["n"] == 1:  # someone else updates the row after our first read
            other = real_get(alert_id)
            other["count"] += 10
            store.replace(other)
        return ent

    store.get = racing_get
    assert core.handle_alert(a, store, cfg, notifier, mins(1)) == "duplicate"
    assert real_get(a.id)["count"] == 12


def test_signed_links(cfg):
    url = core.ack_url(cfg, "a" * 32)
    token = url.split("?t=")[1]
    assert url.startswith("https://router.example/api/ack/" + "a" * 32)
    assert core.verify(cfg, "ack:" + "a" * 32, token)
    assert not core.verify(cfg, "ack:" + "b" * 32, token)
    assert not core.verify(cfg, "ack:" + "a" * 32, None)
    unsigned = replace(cfg, signing_secret="")
    assert not core.verify(unsigned, "ack:x", core.sign(unsigned, "ack:x"))
