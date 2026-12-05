import datetime as dt
import json

from pipeline import send_newsletter as sn


def test_campaign_has_reply_to(monkeypatch):
    meta = {"asOf": dt.date.today().isoformat(), "subject": "S", "preview": "P"}
    pages = {"meta.json": json.dumps(meta).encode(), "email.html": b"<a href='{{ unsubscribe }}'>x</a>"}
    monkeypatch.setattr(sn, "fetch", lambda url: pages[url.rsplit("/", 1)[1]])
    calls = []

    def brevo(method, path, key, body=None):
        calls.append((method, path, body))
        return {"campaigns": []} if method == "GET" else {"id": 7}

    monkeypatch.setattr(sn, "brevo", brevo)
    monkeypatch.setenv("BREVO_API_KEY", "k")
    monkeypatch.setenv("BREVO_LIST_ID", "2")
    monkeypatch.setenv("NEWSLETTER_SENDER_EMAIL", "newsletter@fundkundli.in")
    monkeypatch.delenv("NEWSLETTER_REPLY_TO", raising=False)
    sn.main(["--site", "https://fundkundli.in", "--test-to", "me@example.com"])
    created = next(body for method, path, body in calls if path == "/emailCampaigns")
    assert created["replyTo"] == sn.REPLY_TO == "fundkundli@gmail.com"
    assert created["sender"]["email"] == "newsletter@fundkundli.in"
