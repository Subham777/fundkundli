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


def test_last_friday():
    assert sn.last_friday(dt.date(2026, 12, 5)) == dt.date(2026, 12, 4)    # Saturday -> yesterday
    assert sn.last_friday(dt.date(2026, 12, 4)) == dt.date(2026, 12, 4)    # Friday -> today
    assert sn.last_friday(dt.date(2026, 12, 7)) == dt.date(2026, 12, 4)    # Monday -> last Friday


def test_refuses_a_week_without_its_friday(monkeypatch):
    class Day(dt.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 5)   # a Saturday

    monkeypatch.setattr(sn.dt, "date", Day)
    meta = {"asOf": "2026-12-03", "subject": "S", "preview": "P"}   # Thursday's NAVs: Friday's build is late
    pages = {"meta.json": json.dumps(meta).encode(), "email.html": b"<a href='{{ unsubscribe }}'>x</a>"}
    monkeypatch.setattr(sn, "fetch", lambda url: pages[url.rsplit("/", 1)[1]])
    monkeypatch.setattr(sn, "brevo", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call Brevo")))
    try:
        sn.main(["--site", "https://fundkundli.in"])
    except SystemExit as e:
        assert "before Friday 2026-12-04" in str(e.code)
    else:
        raise AssertionError("should have refused")
    sn.main(["--site", "https://fundkundli.in", "--skip-early"])   # after a Daily update: a quiet skip, not a failure
