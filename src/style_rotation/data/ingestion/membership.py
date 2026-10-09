"""Strict parsing of official index changes; no inferred membership coverage."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit


@dataclass(frozen=True)
class MemberChange:
    effective_date: date
    action: str
    symbol: str
    company: str
    published_date: date
    source_url: str


class _Rows(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.row = []
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self.cell is not None:
            if self.row is not None:
                self.row.append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def parse_sp500_changes(payload: bytes, *, source_url: str) -> tuple[MemberChange, ...]:
    url = urlsplit(source_url)
    if url.scheme != "https" or url.hostname != "press.spglobal.com":
        raise ValueError("membership_untrusted_source")
    published = date.fromisoformat(url.path[1:11])
    parser = _Rows()
    parser.feed(payload.decode("utf-8-sig"))
    result = []
    seen = set()
    for original in parser.rows:
        row = list(original)
        while row and not row[-1]:
            row.pop()
        if not any(cell == "S&P 500" for cell in row):
            continue
        if len(row) != 6 or row[1] != "S&P 500":
            raise ValueError("membership_table_schema_changed")
        if row[2] not in {"Addition", "Deletion"}:
            raise ValueError("membership_unknown_action")
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", row[4]):
            raise ValueError("membership_invalid_symbol")
        raw_date = row[0].replace("Sept", "Sep").replace(".", "")
        effective = None
        for pattern in ("%B %d, %Y", "%b %d, %Y"):
            try:
                effective = datetime.strptime(raw_date, pattern).date()
                break
            except ValueError:
                pass
        if effective is None or effective < published:
            raise ValueError("membership_effective_date_invalid")
        key = (effective, row[4])
        if key in seen:
            raise ValueError("membership_duplicate_or_conflicting_event")
        seen.add(key)
        result.append(
            MemberChange(effective, row[2].lower(), row[4], row[3], published, source_url)
        )
    if not result:
        raise ValueError("membership_no_explicit_sp500_events")
    return tuple(sorted(result, key=lambda e: (e.effective_date, e.symbol, e.action)))


def correct_intervals(
    intervals: tuple[tuple[date, date | None], ...], changes: tuple[MemberChange, ...]
) -> tuple[tuple[date, date | None], ...]:
    """Stage one resolved security's intervals. Never extend an evidence coverage date."""
    if len({event.symbol for event in changes}) > 1:
        raise ValueError("membership_multiple_securities")
    actions: dict[date, str] = {}
    for event in changes:
        if event.effective_date in actions and actions[event.effective_date] != event.action:
            raise ValueError("membership_same_day_conflict")
        actions[event.effective_date] = event.action
    rows = sorted(intervals, key=lambda interval: interval[0])
    for i, (start, end) in enumerate(rows):
        if end is not None and end <= start:
            raise ValueError("membership_invalid_interval")
        if i:
            previous_end = rows[i - 1][1]
            if previous_end is None or previous_end > start:
                raise ValueError("membership_overlapping_intervals")
    for event in sorted(changes, key=lambda e: e.effective_date):
        day = event.effective_date
        active = [
            i for i, (start, end) in enumerate(rows) if start <= day and (end is None or day < end)
        ]
        if event.action == "deletion":
            if not active:
                if any(end == day for _, end in rows):
                    continue  # Same evidence may be replayed.
                raise ValueError("membership_deletion_without_member")
            i = active[0]
            start, _ = rows[i]
            if start == day:
                raise ValueError("membership_same_day_conflict")
            rows[i] = (start, day)
        elif event.action == "addition":
            if active:
                if rows[active[0]][0] == day:
                    continue
                raise ValueError("membership_addition_already_member")
            later = [start for start, _ in rows if start > day]
            if later:
                raise ValueError("membership_change_requires_historical_reconciliation")
            rows.append((day, None))
            rows.sort()
        else:
            raise ValueError("membership_unknown_action")
    return tuple(rows)


@dataclass(frozen=True)
class SymbolEvidence:
    security_sid: str
    symbol: str
    identifier_type: str
    valid_from: date | None
    valid_to: date | None


@dataclass(frozen=True)
class IdentityResolution:
    security_sid: str | None
    status: str


def resolve_event_identity(
    symbol: str, effective: date, evidence: tuple[SymbolEvidence, ...]
) -> IdentityResolution:
    matching = [
        e
        for e in evidence
        if e.symbol == symbol
        and e.identifier_type
        in {"provider_symbol", "acquisition_symbol_current", "acquisition_symbol_hint"}
    ]
    explicit = [e for e in matching if e.identifier_type != "acquisition_symbol_hint"]
    contemporary = {
        e.security_sid
        for e in explicit
        if e.valid_from is not None
        and e.valid_from <= effective
        and (e.valid_to is None or effective < e.valid_to)
    }
    if len(contemporary) == 1:
        return IdentityResolution(next(iter(contemporary)), "identifier_interval_at_event")
    if len(contemporary) > 1:
        return IdentityResolution(None, "ambiguous_identity")
    candidates = {e.security_sid for e in matching}
    if len(candidates) == 1:
        status = (
            "retrospective_identifier_requires_review"
            if explicit
            else "legacy_hint_requires_review"
        )
        return IdentityResolution(next(iter(candidates)), status)
    return IdentityResolution(None, "ambiguous_identity" if candidates else "identity_unresolved")


def issuer_names_agree(official: str, provider: str) -> bool:
    """Exact normalized issuer words; no fuzzy ticker/name substitution."""

    def tokens(value):
        words = re.findall(r"[a-z0-9]+", value.casefold())
        if words and words[0] == "the":
            words.pop(0)
        suffixes = {"inc", "incorporated", "corp", "corporation", "company", "co", "plc", "ltd"}
        while words and words[-1] in suffixes:
            words.pop()
        return words

    left, right = tokens(official), tokens(provider)
    return bool(left) and left == right
