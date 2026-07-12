from datetime import date

import biosimilar
from conftest import make_row


def test_main_does_nothing_when_no_new_rows(monkeypatch, capsys):
    monkeypatch.setattr(biosimilar, "sync_and_diff", lambda: [])

    def boom(*args, **kwargs):
        raise AssertionError("should not be called when there are no new rows")

    monkeypatch.setattr(biosimilar, "summarize_new_products", boom)
    monkeypatch.setattr(biosimilar, "send_email", boom)

    biosimilar.main()

    assert capsys.readouterr().out == ""


def test_main_summarizes_and_sends_when_there_are_new_rows(monkeypatch, capsys):
    new_rows = [make_row("Foo")]
    summarized = [make_row("Foo", summary="Foo summary.")]
    sent = {}

    monkeypatch.setattr(biosimilar, "sync_and_diff", lambda: new_rows)
    monkeypatch.setattr(
        biosimilar, "summarize_new_products", lambda rows: summarized if rows == new_rows else []
    )

    def fake_send_email(subject, text_body, html_body):
        sent["subject"] = subject
        sent["text_body"] = text_body
        sent["html_body"] = html_body

    monkeypatch.setattr(biosimilar, "send_email", fake_send_email)
    monkeypatch.setattr(biosimilar, "EMAIL_TO", "pharmacist@example.com")

    biosimilar.main()

    today_str = date.today().strftime("%B %d, %Y")
    assert sent["subject"] == f"Biosimilar Watchdog - {today_str}"
    assert "Foo summary." in sent["text_body"]
    assert "pharmacist@example.com" in capsys.readouterr().out
