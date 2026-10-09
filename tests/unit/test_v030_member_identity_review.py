import json
from dataclasses import asdict, replace
from unittest.mock import Mock
from uuid import UUID

import pytest

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.member_identity_review import (
    capture_event_identity_review,
    normalized_event,
    reviewed_event_identity,
    validate_review_payload,
)
from style_rotation.data.ingestion.membership import IdentityResolution
from tests.unit.test_v030_membership import event, table


def review_fixture():
    return dict(
        event=normalized_event(asdict(event())),
        status="corroborated_for_retrospective_reconstruction",
        provider_name="Fixture Inc.",
    )


def provider(name="Fixture Inc.", symbol="AVB"):
    return json.dumps(
        dict(chart=dict(result=[dict(meta=dict(symbol=symbol, longName=name))]))
    ).encode()


def test_identity_review_requires_exact_event_and_corroborated_issuer():
    r = review_fixture()
    assert validate_review_payload(r, table(), provider()) == r["event"]
    with pytest.raises(ValueError, match="official_event_differs"):
        validate_review_payload(
            {**r, "event": normalized_event(asdict(replace(event(), action="addition")))},
            table(),
            provider(),
        )
    for payload in (provider(symbol="OTHER"), provider(name="Different issuer")):
        with pytest.raises(ValueError, match="provider_identity_differs"):
            validate_review_payload(r, table(), payload)


def test_stored_review_is_hash_checked_and_cannot_choose_between_conflicting_identities():
    universe = UUID(int=1)
    evt = review_fixture()["event"]
    doc = dict(universe=str(universe), event=evt, review=dict(security_sid=str(UUID(int=2))))
    row = dict(
        artifact_id=UUID(int=3), metadata_document=doc, semantic_fingerprint=sha256_hexdigest(doc)
    )
    connection = Mock()
    connection.execute.return_value.mappings.return_value.all.return_value = [row]
    assert reviewed_event_identity(connection, universe, evt)[0] == UUID(int=2)
    doc["review"]["security_sid"] = str(UUID(int=4))
    with pytest.raises(ValueError, match="hash_differs"):
        reviewed_event_identity(connection, universe, evt)
    row["semantic_fingerprint"] = sha256_hexdigest(doc)
    other = {**doc, "review": dict(security_sid=str(UUID(int=2)))}
    connection.execute.return_value.mappings.return_value.all.return_value = [
        row,
        dict(
            artifact_id=UUID(int=5),
            metadata_document=other,
            semantic_fingerprint=sha256_hexdigest(other),
        ),
    ]
    with pytest.raises(ValueError, match="reviews_conflict"):
        reviewed_event_identity(connection, universe, evt)


def test_unknown_or_ambiguous_identity_never_triggers_provider_guess():
    with pytest.raises(ValueError, match="identity_requires_review"):
        capture_event_identity_review(
            None,
            UUID(int=1),
            review_fixture()["event"],
            {},
            IdentityResolution(None, "ambiguous_identity"),
        )


def test_new_event_corroboration_archives_raw_source_before_admission(monkeypatch):
    from contextlib import nullcontext
    from datetime import UTC, datetime
    from types import SimpleNamespace

    import style_rotation.data.ingestion.member_identity_review as module

    monkeypatch.setattr(
        "style_rotation.data.ingestion.lake.DockerVolumeBlobStore", lambda: object()
    )
    monkeypatch.setattr(
        "style_rotation.data.ingestion.repository.IngestionRepository", lambda *a: object()
    )
    monkeypatch.setattr("curl_cffi.requests.Session", lambda **k: nullcontext(object()))
    payload = provider()
    raw = SimpleNamespace(payload=payload, fetched_at=datetime.now(UTC))
    captured = []

    def capture(*args, **kwargs):
        captured.append(kwargs)
        return UUID(int=8), raw, 200

    monkeypatch.setattr("style_rotation.data.ingestion.providers.capture_http", capture)
    reviewed = []
    monkeypatch.setattr(
        module,
        "record_member_identity_review",
        lambda *args, **kwargs: reviewed.append(args[3]) or UUID(int=9),
    )
    sid, parents = capture_event_identity_review(
        None,
        UUID(int=1),
        review_fixture()["event"],
        dict(snapshot_id=str(UUID(int=7)), content_hash="a" * 64),
        IdentityResolution(str(UUID(int=2)), "legacy_hint_requires_review"),
    )
    assert sid == UUID(int=2) and parents == (UUID(int=9),)
    assert captured[0]["subject_key"] == str(sid)
    assert reviewed[0]["tradability_proven"] is False
    assert reviewed[0]["historical_first_seen_proven"] is False
    raw.payload = provider(name="Different issuer")
    with pytest.raises(ValueError, match="issuer_conflict"):
        capture_event_identity_review(
            None,
            UUID(int=1),
            review_fixture()["event"],
            {},
            IdentityResolution(str(UUID(int=2)), "legacy_hint_requires_review"),
        )
    assert len(reviewed) == 1
