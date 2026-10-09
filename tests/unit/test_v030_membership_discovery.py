from datetime import date

import pytest

from style_rotation.data.ingestion.membership_discovery import discover_archive


def test_archive_discovery_limits_origin_date_and_deduplicates_links():
    raw = b"""<a href="/2026-06-01-A-Set-to-Join-S-P-500?asPDF=1">one</a>
    <a href="https://press.spglobal.com/2026-06-01-A-Set-to-Join-S-P-500">duplicate</a>
    <a href="https://press.spglobal.com.evil.invalid/2026-06-02-B-S-P-500">bad</a>
    <a href="/2026-05-01-C-S-P-500">old</a>
    <a href="/2026-06-02-D-S-P-SmallCap-600">different index</a>"""
    result = discover_archive(raw, date(2026, 6, 1), date(2026, 6, 30))
    assert result["candidate_urls"] == [
        "https://press.spglobal.com/2026-06-01-A-Set-to-Join-S-P-500"
    ]
    assert result["membership_history_complete"] is False
    assert result["earliest_article"] == "2026-05-01"


def test_browser_challenge_is_not_an_empty_successful_scan():
    with pytest.raises(ValueError, match="no_dated_articles"):
        discover_archive(b"<html>Verify browser</html>", date(2026, 6, 1), date(2026, 6, 30))


def test_full_article_scope_keeps_literal_ampersand_and_ignores_footer():
    from style_rotation.data.ingestion.membership_discovery import inspect_membership_article

    prefix = '<div class="wd_news_body">' + "<p>Official announcement context. </p>" * 6
    table = (
        "<table><tr><td>July 2, 2026</td><td>S&P 500</td><td>Addition</td>"
        "<td>Example</td><td>EXM</td><td>Industrials</td></tr></table>"
    )
    url = "https://press.spglobal.com/2026-07-01-Example"
    result = inspect_membership_article((prefix + table + "</div>").encode(), url)
    assert result["status"] == "explicit_events"
    assert result["events"][0]["symbol"] == "EXM"
    result = inspect_membership_article((prefix + "</div>" + table).encode(), url)
    assert result["status"] == "no_sp500_reference"


def test_non_table_reference_requires_review_and_challenge_blocks():
    from style_rotation.data.ingestion.membership_discovery import inspect_membership_article

    url = "https://press.spglobal.com/2026-07-01-Example"
    raw = (
        '<div class="wd_news_body">'
        + "<p>Context. </p>" * 15
        + "<p>S&amp;P 500 constituent is spinning off a business.</p></div>"
    )
    assert inspect_membership_article(raw.encode(), url)["status"] == "narrative_review_required"
    with pytest.raises(ValueError, match="body_missing"):
        inspect_membership_article(b"<html>Verify browser</html>", url)


def test_review_cannot_follow_a_changed_source_body():
    from style_rotation.data.ingestion.membership_discovery import apply_narrative_review

    item = dict(
        status="narrative_review_required",
        source_url="https://press.spglobal.com/example",
        content_hash="a" * 64,
    )
    review = dict(
        source_url=item["source_url"],
        content_hash="a" * 64,
        decision="no_sp500_membership_change",
        reason="Other index only",
        reviewed_at="2026-09-30",
    )
    assert apply_narrative_review(item, review)["status"] == "reviewed_no_sp500_membership_change"
    assert (
        apply_narrative_review({**item, "content_hash": "b" * 64}, review)["status"]
        == item["status"]
    )
    assert apply_narrative_review({**item, "status": "blocked"}, review)["status"] == "blocked"
