import datetime as dt
import json

import pytest

from pipeline import send_newsletter as sn


def fake_site(monkeypatch, as_of: dt.date, html: str = "<a href='{{ unsubscribe }}'>Unsubscribe</a>"):
    pages = {"meta.json": json.dumps({"asOf": as_of.isoformat(), "subject": "S", "preview": "P"}).encode(),
             "email.html": html.encode()}
    monkeypatch.setattr(sn, "fetch", lambda url: pages[url.rsplit("/", 1)[1]])
    calls = []
    monkeypatch.setattr(sn, "brevo", lambda method, path, key, body=None: calls.append((method, path)) or
                        ({"campaigns": []} if method == "GET" else {"id": 7}))
    monkeypatch.setenv("BREVO_API_KEY", "k")
    monkeypatch.setenv("BREVO_LIST_ID", "3")
    monkeypatch.setenv("NEWSLETTER_SENDER_EMAIL", "news@example.com")
    return calls


def test_refuses_stale_issue(monkeypatch):
    calls = fake_site(monkeypatch, dt.date.today() - dt.timedelta(days=sn.MAX_AGE_DAYS + 1))
    with pytest.raises(SystemExit, match="days old"):
        sn.main(["--site", "https://x.test"])
    assert calls == []


def test_refuses_email_without_unsubscribe(monkeypatch):
    calls = fake_site(monkeypatch, dt.date.today(), html="<p>no link</p>")
    with pytest.raises(SystemExit, match="unsubscribe"):
        sn.main(["--site", "https://x.test"])
    assert calls == []


def test_sends_once_and_test_mode(monkeypatch):
    calls = fake_site(monkeypatch, dt.date.today())
    sn.main(["--site", "https://x.test"])
    assert [c[1] for c in calls] == ["/emailCampaigns?type=classic&limit=50&offset=0&sort=desc", "/emailCampaigns",
                                     "/emailCampaigns/7/sendNow"]
    calls.clear()
    sn.main(["--site", "https://x.test", "--test-to", "me@example.com"])
    assert calls[-1] == ("POST", "/emailCampaigns/7/sendTest")


def test_skips_week_already_sent(monkeypatch):
    calls = fake_site(monkeypatch, dt.date.today())
    y, w, _ = dt.date.today().isocalendar()
    monkeypatch.setattr(sn, "brevo", lambda method, path, key, body=None: calls.append((method, path)) or
                        {"campaigns": [{"name": f"Fund Kundli weekly {y}-W{w:02d}", "status": "sent"}]})
    sn.main(["--site", "https://x.test"])
    assert [c[0] for c in calls] == ["GET"]
