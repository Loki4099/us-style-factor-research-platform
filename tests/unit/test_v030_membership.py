from datetime import date

import pytest

from style_rotation.data.ingestion.membership import (
    MemberChange,
    correct_intervals,
    parse_sp500_changes,
)

URL = "https://press.spglobal.com/2026-08-13-fixture"


def table(action="Deletion", index="S&P 500", symbol="AVB"):
    return (
        f"<table><tr><td>August 18, 2026</td><td>{index}</td>"
        f"<td>{action}</td><td>Fixture</td><td>{symbol}</td>"
        "<td>Sector</td></tr></table>"
    ).encode()


def event(action="deletion", day=date(2026, 8, 18)):
    return MemberChange(day, action, "AVB", "Fixture", date(2026, 8, 13), URL)


def test_parse_exact_index_and_explicit_effective_date():
    events = parse_sp500_changes(table() + table(index="S&P MidCap 400"), source_url=URL)
    assert len(events) == 1
    assert events[0].effective_date == date(2026, 8, 18)
    assert events[0].published_date == date(2026, 8, 13)


@pytest.mark.parametrize(
    "payload",
    [b"access denied", table(index="S&P 100"), table(action="Unknown"), table() + table()],
)
def test_bad_evidence_never_becomes_an_empty_success(payload):
    with pytest.raises(ValueError):
        parse_sp500_changes(payload, source_url=URL)


def test_only_official_https_source():
    with pytest.raises(ValueError, match="untrusted"):
        parse_sp500_changes(table(), source_url="https://example.com/2026-08-13-fixture")


def test_exit_preserves_prior_history_and_is_idempotent():
    old = ((date(2007, 1, 10), None),)
    result = correct_intervals(old, (event(),))
    assert result == ((date(2007, 1, 10), date(2026, 8, 18)),)
    assert old == ((date(2007, 1, 10), None),)
    assert correct_intervals(result, (event(),)) == result


def test_reentry_creates_separate_interval():
    old = ((date(2007, 1, 10), date(2024, 6, 24)),)
    result = correct_intervals(old, (event("addition"),))
    assert result == (*old, (date(2026, 8, 18), None))


def test_missing_or_conflicting_history_fails_closed():
    with pytest.raises(ValueError, match="without_member"):
        correct_intervals((), (event(),))
    with pytest.raises(ValueError, match="already_member"):
        correct_intervals(((date(2007, 1, 10), None),), (event("addition"),))


def test_official_layout_spans_and_empty_trailing_cells_are_not_missing_fields():
    html = (
        table()
        .replace(b"<td>Deletion", b'<td colspan="2">Deletion')
        .replace(b"</tr>", b"<td></td></tr>")
    )
    assert len(parse_sp500_changes(html, source_url=URL)) == 1


def test_real_missing_cell_is_not_inferred_from_previous_row():
    with pytest.raises(ValueError, match="schema_changed"):
        parse_sp500_changes(table().replace(b"<td>August 18, 2026</td>", b""), source_url=URL)


def test_same_day_conflicting_changes_are_not_applied():
    with pytest.raises(ValueError, match="same_day_conflict"):
        correct_intervals(((date(2007, 1, 10), None),), (event(), event("addition")))


@pytest.mark.parametrize(
    "start,end,status",
    [
        (date(2026, 8, 1), date(2026, 9, 1), "identifier_interval_at_event"),
        (date(2026, 9, 1), None, "retrospective_identifier_requires_review"),
        (date(2026, 8, 1), date(2026, 8, 18), "retrospective_identifier_requires_review"),
    ],
)
def test_identity_resolution_preserves_effective_date_boundary(start, end, status):
    from style_rotation.data.ingestion.membership import SymbolEvidence, resolve_event_identity

    result = resolve_event_identity(
        "RDDT",
        date(2026, 8, 18),
        (SymbolEvidence("stable-cusip-id", "RDDT", "provider_symbol", start, end),),
    )
    assert result.security_sid == "stable-cusip-id"
    assert result.status == status


def test_identity_hint_is_not_dated_evidence():
    from style_rotation.data.ingestion.membership import SymbolEvidence, resolve_event_identity

    result = resolve_event_identity(
        "EA",
        date(2026, 8, 5),
        (SymbolEvidence("legacy-id", "EA", "acquisition_symbol_hint", None, None),),
    )
    assert result.status == "legacy_hint_requires_review"


def test_ambiguous_symbol_does_not_choose_first_security():
    from style_rotation.data.ingestion.membership import SymbolEvidence, resolve_event_identity

    evidence = tuple(
        SymbolEvidence(s, "P", "provider_symbol", date(2026, 1, 1), None) for s in ("old", "new")
    )
    result = resolve_event_identity("P", date(2026, 9, 21), evidence)
    assert result.security_sid is None and result.status == "ambiguous_identity"


def test_issuer_name_corroboration_is_not_fuzzy_or_ticker_only():
    from style_rotation.data.ingestion.membership import issuer_names_agree
    assert issuer_names_agree("Bloom Energy","Bloom Energy Corporation")
    assert issuer_names_agree("The Trade Desk","Trade Desk, Inc.")
    assert not issuer_names_agree("Bloom Energy","Bloom Holdings Inc.")
    assert not issuer_names_agree("Everpure","P")
    assert not issuer_names_agree("", "Inc.")
