"""Discover official dated archive links; discovery is not proof of membership completeness."""

import re
from datetime import date
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit


class ArchiveLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.articles = set()
        self.archive_pages = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if not href:
            return
        parsed = urlsplit(urljoin("https://press.spglobal.com/", href))
        if parsed.scheme != "https" or parsed.netloc != "press.spglobal.com":
            return
        query = parse_qs(parsed.query)
        if (
            parsed.path in {"/", "/index.php"}
            and query.get("s") == ["2429"]
            and query.get("category") == ["784"]
            and query.get("o", [""])[0].isdigit()
        ):
            self.archive_pages.add(
                urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
            )
        if re.match(r"/\d{4}-\d{2}-\d{2}-", parsed.path):
            self.articles.add(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "")))


def discover_archive(payload, start, end):
    parser = ArchiveLinks()
    parser.feed(payload.decode("utf-8"))
    if not parser.articles:
        raise ValueError("membership_archive_has_no_dated_articles")
    dated = [(date.fromisoformat(urlsplit(url).path[1:11]), url) for url in parser.articles]
    return dict(
        archive_pages=sorted(parser.archive_pages),
        earliest_article=min(day for day, _ in dated).isoformat(),
        latest_article=max(day for day, _ in dated).isoformat(),
        article_urls=sorted(url for day, url in dated if start <= day <= end),
        candidate_urls=sorted(
            url for day, url in dated if start <= day <= end and "s-p-500" in url.lower()
        ),
        discovery_scope="headline_candidates_only",
        membership_history_complete=False,
    )


class ArticleBody(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.parts = []
        self.text = []
        self.found = False

    def handle_starttag(self, tag, attrs):
        if tag == "div" and "wd_news_body" in dict(attrs).get("class", "").split():
            if self.found:
                raise ValueError("membership_article_multiple_bodies")
            self.depth, self.found = 1, True
            return
        if self.depth:
            if tag == "div":
                self.depth += 1
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.depth:
            if tag == "div":
                self.depth -= 1
            if self.depth:
                self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.depth:
            from html import escape

            self.parts.append(escape(data))
            self.text.append(data)

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")


def inspect_membership_article(payload, source_url):
    from dataclasses import asdict
    from html import unescape

    from style_rotation.data.ingestion.membership import parse_sp500_changes

    body = ArticleBody()
    body.feed(payload.decode("utf-8-sig"))
    if not body.found or body.depth or len(" ".join(body.text)) < 100:
        raise ValueError("membership_article_body_missing_or_truncated")
    try:
        events = parse_sp500_changes("".join(body.parts).encode(), source_url=source_url)
        return dict(status="explicit_events", events=[asdict(e) for e in events])
    except ValueError as error:
        if str(error) != "membership_no_explicit_sp500_events":
            raise
    narrative = unescape(" ".join(body.text))
    narrative = re.split(r"ABOUT\s+S&P\s+DOW\s+JONES", narrative, flags=re.I)[0]
    narrative = " ".join(narrative.split())
    relevant = re.search(r"S&P\s*500", narrative, re.I)
    return dict(
        status="narrative_review_required" if relevant else "no_sp500_reference",
        events=[],
        narrative=narrative if relevant else None,
    )


def apply_narrative_review(item, review):
    """A review applies to these exact bytes, never to a URL indefinitely."""
    if item["status"] != "narrative_review_required" or review is None:
        return item
    if (
        review.get("source_url") != item["source_url"]
        or review.get("content_hash") != item["content_hash"]
        or review.get("decision") != "no_sp500_membership_change"
        or not review.get("reason")
        or not review.get("reviewed_at")
    ):
        return item
    return {**item, "status": "reviewed_no_sp500_membership_change", "review": review}
