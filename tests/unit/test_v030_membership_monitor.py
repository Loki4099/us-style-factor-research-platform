from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from style_rotation.data.ingestion import membership_monitor as monitor


def setup_scan(monkeypatch, *, challenge=False):
    c = Mock()
    c.scalar.return_value = None
    c.execute.return_value.mappings.return_value.first.return_value = None
    engine = Mock()
    engine.url.database = "style_rotation_v030_candidate"
    engine.connect.side_effect = lambda: nullcontext(c)
    prefix = '<div class="wd_news_body">' + "<p>Official announcement context. </p>" * 6
    table = (
        "<table><tr><td>July 2, 2026</td><td>S&amp;P 500</td><td>Addition</td>"
        "<td>Example</td><td>EXM</td><td>Industrials</td></tr></table>"
    )
    bodies = [
        b'<a href="/2026-07-01-Other-Index-Headline">article</a>',
        b"<html>Verify browser</html>" if challenge else (prefix + table + "</div>").encode(),
    ]
    captures = []

    def capture(repo, **kwargs):
        captures.append(kwargs["url"])
        return "snapshot", SimpleNamespace(payload=bodies.pop(0)), 200

    monkeypatch.setattr(monitor, "capture_http", capture)
    persist = Mock()
    monkeypatch.setattr(monitor, "persist_events", persist)
    return engine, captures, persist


def test_full_body_discovery_is_automatic_but_not_membership_approval(monkeypatch):
    engine, captures, persist = setup_scan(monkeypatch)
    result = monitor.scan_membership(
        engine, "universe", date(2026, 6, 1), date(2026, 7, 3), client=Mock(), lake=Mock()
    )
    assert len(captures) == 2  # title did not mention S&P500
    assert result["event_count"] == 1
    assert persist.call_args.args[-1]["events"][0]["symbol"] == "EXM"
    assert result["archive_reaches_window_start"] is False
    assert result["membership_history_complete"] is False
    assert result["membership_release_activated"] is False


def test_challenge_page_is_visible_review_blocker_not_no_changes(monkeypatch):
    engine, _, persist = setup_scan(monkeypatch, challenge=True)
    result = monitor.scan_membership(
        engine, "universe", date(2026, 6, 1), date(2026, 7, 3), client=Mock(), lake=Mock()
    )
    assert result["review_required"] == 1
    assert result["articles"][0]["status"] == "blocked"
    persist.assert_not_called()


def test_shutdown_stops_before_new_network_request(monkeypatch):
    engine, captures, _ = setup_scan(monkeypatch)
    with pytest.raises(RuntimeError, match="monitor_stopped"):
        monitor.scan_membership(
            engine,
            "universe",
            date(2026, 6, 1),
            date(2026, 7, 3),
            stop=Mock(is_set=lambda: True),
            client=Mock(),
            lake=Mock(),
        )
    assert not captures


def test_scan_is_candidate_only():
    engine = Mock()
    engine.url.database = "production"
    with pytest.raises(ValueError, match="requires_candidate"):
        monitor.scan_membership(engine, "u", date(2026, 6, 1), date(2026, 7, 3))


def test_review_can_ignore_dynamic_wrapper_but_not_article_change():
    body = b'<div class="wd_news_body">' + b"Official article context. " * 8 + b"</div>"
    assert monitor.same_article_body(
        b"<aside>yesterday</aside>" + body, b"<aside>today</aside>" + body
    )
    assert not monitor.same_article_body(body, body.replace(b"context", b"changed"))
    assert not monitor.same_article_body(b"<html>challenge</html>", b"<html>challenge</html>")
    assert not monitor.same_article_body(body[:-6], body[:-6])
