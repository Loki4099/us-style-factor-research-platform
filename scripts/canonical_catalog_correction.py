"""Apply evidence-reviewed listing date corrections only under exclusive offline leases."""

import json
from datetime import date

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest


def correct_listing_start(
    engine, *, listing_sid, expected_start, corrected_start, source_snapshot_id, reason
):
    """A migration-only exception to catalog immutability, with permanent before/after evidence."""
    if not isinstance(expected_start, date) or not isinstance(corrected_start, date) or not reason:
        raise ValueError("catalog_correction_requires_explicit_dates_and_reason")
    with engine.connect() as lease:
        acquired = []
        try:
            for key in (250018525, 300029001):
                if not lease.scalar(text("SELECT pg_try_advisory_lock(:key)"), dict(key=key)):
                    raise ValueError("catalog_correction_requires_stopped_runtime")
                acquired.append(key)
            with engine.begin() as c:
                c.execute(text("LOCK TABLE catalog.listing IN ACCESS EXCLUSIVE MODE"))
                prior = dict(
                    c.execute(
                        text("SELECT * FROM catalog.listing WHERE listing_sid=:id"),
                        dict(id=listing_sid),
                    )
                    .mappings()
                    .one()
                )
                if prior["valid_from"] != expected_start:
                    raise ValueError("catalog_correction_expected_date_changed")
                if prior["valid_to"] is not None and corrected_start >= prior["valid_to"]:
                    raise ValueError("catalog_correction_invalid_interval")
                if not c.scalar(
                    text("SELECT EXISTS(SELECT 1 FROM data.source_snapshot WHERE snapshot_id=:id)"),
                    dict(id=source_snapshot_id),
                ):
                    raise ValueError("catalog_correction_source_missing")
                after = dict(prior, valid_from=corrected_start)
                identity = sha256_hexdigest(
                    dict(before=prior, after=after, source=source_snapshot_id, reason=reason)
                )
                c.execute(
                    text("""INSERT INTO catalog.offline_correction_audit
                    (correction_id,listing_sid,before_document,after_document,
                     source_snapshot_id,reason)
                    VALUES(:key,:id,CAST(:before AS jsonb),
                           CAST(:after AS jsonb),:source,:reason)"""),
                    dict(
                        key=identity,
                        id=listing_sid,
                        before=json.dumps(prior, default=str),
                        after=json.dumps(after, default=str),
                        source=source_snapshot_id,
                        reason=reason,
                    ),
                )
                c.execute(text("ALTER TABLE catalog.listing DISABLE TRIGGER trg_listing_immutable"))
                c.execute(
                    text("UPDATE catalog.listing SET valid_from=:day WHERE listing_sid=:id"),
                    dict(day=corrected_start, id=listing_sid),
                )
                c.execute(text("ALTER TABLE catalog.listing ENABLE TRIGGER trg_listing_immutable"))
                return identity
        finally:
            for key in reversed(acquired):
                lease.execute(text("SELECT pg_advisory_unlock(:key)"), dict(key=key))
