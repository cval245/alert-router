import json

import azure.functions as func
import pytest
import samples

from router import core, handlers


@pytest.fixture(autouse=True)
def wired(cfg, store, notifier, monkeypatch):
    monkeypatch.setattr(handlers, "_state", {"cfg": cfg, "store": store, "notifier": notifier})
    monkeypatch.setattr(handlers, "_health_cache", {"at": 0.0, "ok": False})


def request(method, path, params=None, route=None, body=b""):
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
    return func.HttpRequest(
        method, f"https://router.example/api/{path}", params=params or {}, route_params=route or {}, body=body
    )


def ingest(source, body, token="ingest-token", **params):
    return handlers.ingest(
        request("POST", f"ingest/{source}", {"token": token, **params}, {"source": source}, body)
    )


def text(resp):
    return resp.get_body().decode()


def test_ingest_requires_token(notifier):
    assert ingest("azure", samples.azure(), token="wrong").status_code == 401
    assert ingest("azure", samples.azure(), token="").status_code == 401
    assert notifier.sent == []


def test_ingest_azure_lifecycle(notifier):
    assert text(ingest("azure", samples.azure())) == "fired"
    assert text(ingest("azure", samples.azure())) == "duplicate"
    assert text(ingest("azure", samples.azure("Resolved"))) == "resolved"
    assert notifier.kinds() == ["fired", "resolved"]


def test_ingest_aws_alarm_with_default_severity(store):
    assert text(ingest("aws", samples.classic_alarm(), severity="warning")) == "fired"
    assert store.list_by_status("firing")[0]["severity"] == "warning"
    assert text(ingest("aws", samples.eventbridge_alarm())) == "duplicate"
    assert text(ingest("aws", samples.classic_alarm("INSUFFICIENT_DATA"))) == "ignored"
    assert text(ingest("aws", samples.classic_alarm("OK"))) == "resolved"


def test_sns_subscription_confirmation(monkeypatch):
    fetched = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(handlers.urllib.request, "urlopen", lambda url, timeout: fetched.append(url) or Resp())
    good = "https://sns.us-east-1.amazonaws.com/?Action=ConfirmSubscription&Token=abc"
    body = {"Type": "SubscriptionConfirmation", "TopicArn": "arn:aws:sns:us-east-1:1:t", "SubscribeURL": good}
    assert text(ingest("aws", body)) == "subscription confirmed"
    assert fetched == [good]

    for bad in ("https://evil.example/?x=sns.us-east-1.amazonaws.com", "http://sns.us-east-1.amazonaws.com/", None):
        assert ingest("aws", {**body, "SubscribeURL": bad}).status_code == 400
    assert fetched == [good]


def test_sns_topic_allow_list(cfg, monkeypatch):
    from dataclasses import replace

    handlers._state["cfg"] = replace(cfg, aws_topic_arns=["arn:aws:sns:us-east-1:123456789012:alerts-critical"])
    assert text(ingest("aws", samples.classic_alarm())) == "fired"
    other = samples.sns("hello", topic="arn:aws:sns:us-east-1:999:someone-elses")
    assert ingest("aws", other).status_code == 403


def test_ingest_rejects_bad_input():
    assert ingest("azure", b"not json").status_code == 400
    assert ingest("azure", [1, 2]).status_code == 400
    assert ingest("azure", {"some": "other schema"}).status_code == 400
    assert ingest("generic", {}).status_code == 400
    assert ingest("pagerduty", {}).status_code == 404


def test_ack_get_never_changes_state_and_post_does(cfg, store, notifier):
    ingest("generic", {"title": "<b>queue backlog</b>", "severity": "critical"})
    ent = store.list_by_status("firing")[0]
    token = core.sign(cfg, "ack:" + ent["id"])
    route = {"id": ent["id"]}

    page = handlers.ack(request("GET", "ack/x", {"t": token}, route))
    assert page.status_code == 200 and "<form" in text(page)
    assert "&lt;b&gt;queue backlog&lt;/b&gt;" in text(page) and "<b>queue" not in text(page)
    assert store.get(ent["id"])["status"] == "firing"

    done = handlers.ack(request("POST", "ack/x", {"t": token}, route, b"by=Sam+Lee"))
    assert done.status_code == 200 and "Acknowledged" in text(done)
    assert store.get(ent["id"])["acked_by"] == "Sam Lee"
    assert notifier.kinds() == ["fired", "acked"]

    again = handlers.ack(request("POST", "ack/x", {"t": token}, route))
    assert "Already acknowledged by Sam Lee" in text(again)
    assert "Already acked by Sam Lee" in text(handlers.ack(request("GET", "ack/x", {"t": token}, route)))


def test_ack_from_push_button_has_no_form_body(cfg, store):
    ingest("generic", {"title": "x", "severity": "critical"})
    ent = store.list_by_status("firing")[0]
    handlers.ack(request("POST", "ack/x", {"t": core.sign(cfg, "ack:" + ent["id"])}, {"id": ent["id"]}))
    assert store.get(ent["id"])["acked_by"] == "push notification"


def test_ack_rejects_bad_signature(cfg, store):
    ingest("generic", {"title": "x"})
    ent = store.list_by_status("firing")[0]
    for t in (None, "", "0" * 32, "view-token", core.sign(cfg, "ack:" + "f" * 32)):
        assert handlers.ack(request("POST", "ack/x", {"t": t} if t is not None else {}, {"id": ent["id"]})).status_code == 403
    assert handlers.ack(request("GET", "ack/x", {"t": "x"}, {"id": "../../etc"})).status_code == 403
    assert store.get(ent["id"])["status"] == "firing"


def test_status_page(cfg):
    ingest("generic", {"title": "<script>alert(1)</script>", "severity": "critical", "link": "javascript:x"})
    assert handlers.alerts(request("GET", "alerts")).status_code == 401
    assert handlers.alerts(request("GET", "alerts", {"t": "ingest-token"})).status_code == 401
    page = handlers.alerts(request("GET", "alerts", {"t": "view-token"}))
    body = text(page)
    assert page.status_code == 200
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)" not in body and "javascript:x" not in body
    assert "acknowledge</a>" in body and "fired" in body


def test_health_follows_the_timer(store):
    assert handlers.health(request("GET", "health")).status_code == 503
    handlers._health_cache["at"] = 0.0
    handlers.tick()
    ok = handlers.health(request("GET", "health"))
    assert ok.status_code == 200 and text(ok) == "router-ok"

    from datetime import timedelta

    store.set_tick(core.utcnow() - timedelta(minutes=10))
    handlers._health_cache["at"] = 0.0
    stale = handlers.health(request("GET", "health"))
    assert stale.status_code == 503 and text(stale) == "router-stale"
