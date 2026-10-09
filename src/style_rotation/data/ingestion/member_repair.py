"""Evidence-bound correction of derived membership exits, not price-based inference."""

from datetime import date

from style_rotation.core.canonical import sha256_hexdigest


def restore_derived_exits(rows, events, *, observed_at, evidence_hash):
    result = [dict(row) for row in rows]
    seen = set()
    for event in events:
        sid = str(event["security_sid"])
        if sid in seen or event["event_type"] != "remove":
            raise ValueError("invalid_derived_exit_evidence")
        seen.add(sid)
        day = date.fromisoformat(event["effective_session"][:10])
        matches = [r for r in result if str(r["security_sid"]) == sid and r["effective_to"] == day]
        if len(matches) != 1:
            raise ValueError("derived_exit_does_not_match_exact_interval")
        row = matches[0]
        if any(str(r["security_sid"]) == sid and r["effective_from"] >= day for r in result):
            raise ValueError("derived_exit_has_later_membership_events")
        row.update(
            effective_to=None,
            known_at=observed_at,
            knowledge_class="retrospective_derived_exit_correction",
            source_fingerprint=sha256_hexdigest(
                dict(prior=row["source_fingerprint"], event=event, evidence=evidence_hash)
            ),
        )
    return result


def canonical_security(sid, day, links, *, known_at):
    """Resolve one reviewed duplicate identity; cycles and ambiguous links are errors."""
    visited = set()
    current = str(sid)
    while True:
        if current in visited:
            raise ValueError("security_identity_cycle")
        visited.add(current)
        matches = [
            r
            for r in links
            if str(r["alias_security_sid"]) == current
            and r["effective_from"] <= day
            and (r["effective_to"] is None or day < r["effective_to"])
            and r["known_at"] <= known_at
        ]
        if len(matches) > 1:
            raise ValueError("ambiguous_security_identity")
        if not matches:
            return current
        current = str(matches[0]["canonical_security_sid"])
