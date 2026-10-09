"""Maintenance-only full-source correction. No consumer-side repair or tolerance changes."""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, quote, urlparse

import pandas as pd
from sqlalchemy import text

from style_rotation.data.baseline import RevisionInput
from style_rotation.data.refresh.cleaning import clean_yahoo_chart_payload

POLICY = "canonical_full_source_history.v1"


def require_complete_history(frame, old, *, listing_sid, security_sid, currency, target):
    frame = frame.copy()
    required = {"listing_sid", "security_sid", "session_date", "currency"}
    if frame.empty or not required <= set(frame):
        raise ValueError("full_history_schema_or_rows_missing")
    if set(frame.listing_sid.astype(str)) != {str(listing_sid)} or set(
        frame.security_sid.astype(str)
    ) != {str(security_sid)}:
        raise ValueError("full_history_identity_differs")
    if set(frame.currency) != {currency}:
        raise ValueError("full_history_currency_differs")
    frame["session_date"] = pd.to_datetime(frame.session_date)
    if frame.session_date.duplicated().any():
        raise ValueError("full_history_duplicate_session")
    expected = set(pd.to_datetime(old.session_date))
    observed = set(frame.session_date)
    if not expected <= observed:
        raise ValueError(
            "full_history_would_lose_existing_sessions:" + str(len(expected - observed))
        )
    if frame.session_date.max().date() < target:
        raise ValueError("full_history_target_not_reached")
    if frame.session_date.max().date() > target:
        raise ValueError("full_history_after_target")
    return frame.sort_values("session_date").reset_index(drop=True)


def rebuild_complete_history(engine, lake, listing, old, target, *, minimum_fetched_at=None):
    """Reuse a complete raw capture, otherwise capture once through the existing raw lake."""
    from curl_cffi import requests

    from style_rotation.data.ingestion.providers import capture_http
    from style_rotation.data.ingestion.repository import IngestionRepository

    old, boundary = qualified_prior_sessions(engine, listing, old)
    start = pd.to_datetime(old.session_date).min().date()
    if listing["market_key"] == "CN":
        return _rebuild_cn_history(
            engine, lake, listing, old, target, minimum_fetched_at=minimum_fetched_at
        )
    if listing["market_key"] != "US":
        raise ValueError("full_source_correction_requires_supported_market")
    with engine.connect() as c:
        symbols = set(
            c.execute(
                text("""SELECT identifier_value FROM catalog.identifier_interval
          WHERE security_sid=:sid AND identifier_type IN
            ('acquisition_symbol_current','acquisition_symbol_hint','provider_symbol')
            AND (valid_from IS NULL OR valid_from<=:day) AND (valid_to IS NULL OR valid_to>:day)"""),
                dict(sid=listing["security_sid"], day=target),
            ).scalars()
        )
        if not symbols:
            raise ValueError("full_history_provider_identity_missing")
        if len(symbols) != 1:
            raise ValueError("full_history_provider_identity_ambiguous")
        symbol = next(iter(symbols))
        prior = list(
            c.execute(
                text("""SELECT snapshot_id,content_hash,fetched_at,
          request_parameters->>'url' AS url FROM data.source_snapshot
          WHERE request_parameters->>'url' LIKE :symbol
            AND fetched_at<=now() ORDER BY fetched_at DESC"""),
                dict(symbol="%/" + quote(symbol) + "?%"),
            ).mappings()
        )
    end = target + timedelta(days=1)

    def stamp(d):
        return int(datetime.combine(d, datetime.min.time(), tzinfo=UTC).timestamp())

    from style_rotation.data.security_distribution import read_distributions
    distributions = read_distributions(engine, [listing["security_sid"]], known_at=datetime.now(UTC)).get(listing["security_sid"], ())

    def clean(payload, captured):
        # One common source cleaner for ingestion, migration, and governed corrections.
        frame = clean_yahoo_chart_payload(
            payload,
            symbol=symbol,
            listing_sid=str(listing["listing_sid"]),
            security_sid=str(listing["security_sid"]),
            as_of_at=captured,
            coordinate_required_start=start,
            listing_start=boundary,
            distributions=distributions,
            exclude_incomplete_observations=True,
            exclude_invalid_observations=True,
        ).reset_index()
        frame = frame.loc[pd.to_datetime(frame.session_date).dt.date.between(start, target)]
        return require_complete_history(
            frame,
            old,
            listing_sid=listing["listing_sid"],
            security_sid=listing["security_sid"],
            currency=listing["currency"],
            target=target,
        )

    seen = set()
    for r in prior:
        if minimum_fetched_at is not None and r["fetched_at"] < minimum_fetched_at:
            continue
        params = parse_qs(urlparse(r["url"]).query)
        try:
            lo, hi = int(params["period1"][0]), int(params["period2"][0])
        except (KeyError, ValueError):
            continue
        if lo > stamp(start) or hi < stamp(end) or r["content_hash"] in seen:
            continue
        seen.add(r["content_hash"])
        payload = lake.read(r["content_hash"])  # Integrity failures must not be hidden.
        try:
            frame = clean(payload, r["fetched_at"])
        except (ValueError, KeyError):
            continue  # A stale/incomplete capture is not a qualified replacement.
        return frame, RevisionInput(
            "source_snapshot", r["snapshot_id"], r["content_hash"], POLICY, 0
        )
    repo = IngestionRepository(engine, lake)
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
        f"?period1={stamp(start)}&period2={stamp(end)}&interval=1d"
        "&events=div%2Csplits%2CcapitalGains&includeAdjustedClose=true"
    )
    with requests.Session(impersonate="chrome") as client:
        snapshot, raw, status = capture_http(
            repo, client=client, url=url, series_key=POLICY, subject_key=str(listing["listing_sid"])
        )
    if status != 200:
        raise ValueError("full_history_source_unavailable:" + str(status))
    frame = clean(raw.payload, raw.fetched_at)
    with engine.connect() as c:
        digest = c.scalar(
            text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
            dict(id=snapshot),
        )
    return frame, RevisionInput("source_snapshot", snapshot, digest, POLICY, 0)


def _rebuild_cn_history(engine, lake, listing, old, target, *, minimum_fetched_at=None):
    """Use the same raw-first Sina pair and cleaner as normal CN maintenance."""
    import hashlib

    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.data.ingestion.pipeline import RawFirstProvider
    from style_rotation.data.ingestion.repository import IngestionRepository
    from style_rotation.data.providers.snapshots import RawFetch
    from style_rotation.data.refresh.cn_sina import clean_akshare_sina_payload
    from style_rotation.data.refresh.planning import ProviderFetchRequest

    start = pd.to_datetime(old.session_date).min().date()
    with engine.connect() as c:
        symbols = set(
            c.execute(
                text("""SELECT lower(identifier_value) FROM catalog.identifier_interval
          WHERE security_sid=:sid AND provider_key='akshare_sina'
            AND identifier_type IN (
              'acquisition_symbol_current','acquisition_symbol_hint','provider_symbol')
            AND (valid_from IS NULL OR valid_from<=:day) AND (valid_to IS NULL OR valid_to>:day)"""),
                dict(sid=listing["security_sid"], day=target),
            ).scalars()
        )
        if not symbols:
            raise ValueError("full_history_provider_identity_missing")
        if len(symbols) != 1:
            raise ValueError("full_history_provider_identity_ambiguous")
        symbol = next(iter(symbols))
        prior = list(
            c.execute(
                text("""SELECT snapshot_id,content_hash,fetched_at FROM data.source_snapshot
            WHERE lower(request_parameters->>'provider_symbol')=:symbol
              AND response_metadata->>'provider_key'='akshare_sina'
            ORDER BY fetched_at DESC"""),
                dict(symbol=symbol),
            ).mappings()
        )

    def clean(payload, captured):
        frame = clean_akshare_sina_payload(
            payload,
            symbol=symbol,
            listing_sid=str(listing["listing_sid"]),
            security_sid=str(listing["security_sid"]),
            as_of_at=captured,
            end_exclusive=target + timedelta(days=1),
        ).reset_index()
        frame = frame.loc[pd.to_datetime(frame.session_date).dt.date.between(start, target)]
        return require_complete_history(
            frame,
            old,
            listing_sid=listing["listing_sid"],
            security_sid=listing["security_sid"],
            currency=listing["currency"],
            target=target,
        )

    for row in prior:
        if minimum_fetched_at is not None and row["fetched_at"] < minimum_fetched_at:
            continue
        payload = lake.read(row["content_hash"])
        try:
            frame = clean(payload, row["fetched_at"])
        except (ValueError, KeyError):
            continue
        return frame, RevisionInput(
            "source_snapshot", row["snapshot_id"], row["content_hash"], POLICY, 0
        )
    repo = IngestionRepository(engine, lake)
    request = ProviderFetchRequest(
        subject_key=str(listing["listing_sid"]),
        provider_symbol=symbol,
        start=start,
        end_exclusive=target + timedelta(days=1),
        request_fingerprint=sha256_hexdigest(
            dict(policy=POLICY, listing=listing["listing_sid"], start=start, target=target)
        ),
    )
    response = RawFirstProvider(repo, "CN").fetch(request)
    raw = RawFetch(
        response.requested_at,
        response.fetched_at,
        response.as_of_at,
        "application/json",
        dict(provider_symbol=symbol, start=str(start), end_exclusive=str(request.end_exclusive)),
        dict(
            response.response_metadata,
            provider_key="akshare_sina",
            parser_version=response.parser_version,
        ),
        response.payload,
    )
    snapshot = repo.capture(raw, series_key=POLICY, subject_key=request.subject_key)
    return clean(raw.payload, raw.fetched_at), RevisionInput(
        "source_snapshot", snapshot, hashlib.sha256(raw.payload).hexdigest(), POLICY, 0
    )


def qualified_prior_sessions(engine, listing, old):
    """Exclude pre-listing history only with a matching immutable correction audit.

    Ordinary listing dates (including observation/venue dates) do not authorize
    dropping historical coverage. An explicitly reviewed narrowing does.
    """
    from contextlib import nullcontext
    from datetime import date

    with engine.connect() if hasattr(engine, "connect") else nullcontext(engine) as c:
        audits = list(
            c.execute(
                text("""SELECT a.before_document,a.after_document,
            a.correction_id FROM catalog.offline_correction_audit a
            JOIN data.source_snapshot s ON s.snapshot_id=a.source_snapshot_id
            WHERE a.listing_sid=:id ORDER BY a.applied_at DESC"""),
                dict(id=listing["listing_sid"]),
            ).mappings()
        )
    for audit in audits:
        before = date.fromisoformat(audit["before_document"]["valid_from"])
        after = date.fromisoformat(audit["after_document"]["valid_from"])
        if after == listing["valid_from"] and after > before:
            return old.loc[pd.to_datetime(old.session_date).dt.date >= after].copy(), after
    return old, None
