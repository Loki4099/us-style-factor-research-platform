"""Candidate asset-owned state revisions with immutable evidence and fenced heads."""

import json
from dataclasses import asdict, replace
from datetime import date, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_availability import (
    AssetStatusInterval,
    AssetStatusReference,
    legacy_status_reference,
)


def _document(reference):
    return json.loads(json.dumps(asdict(reference), default=str))


def _reference(doc):
    return AssetStatusReference(
        UUID(doc["security_sid"]),
        doc["source_kind"],
        UUID(doc["source_revision_id"]),
        doc["source_fingerprint"],
        datetime.fromisoformat(doc["knowledge_cutoff"]),
        tuple(
            AssetStatusInterval(
                date.fromisoformat(i["effective_from"]),
                date.fromisoformat(i["effective_to"]),
                i["data_admitted"],
                i["has_usable_market_data"],
                i["is_tradable"],
                i["quarantined"],
                datetime.fromisoformat(i["observed_at"]) if i["observed_at"] else None,
                tuple(i["reason_codes"]),
            )
            for i in doc["intervals"]
        ),
    )


def merge_status_sources(sources):
    """Union compatible evidence; never let a new quote override a quarantine.

    Conflicting sources require a reviewed new policy, not source ordering.
    This admission path deliberately cannot authorize quarantine recovery.
    """
    if not sources or len({r.security_sid for r in sources}) != 1:
        raise ValueError("asset_status_sources_identity_invalid")
    intervals = [i for r in sources for i in r.intervals]
    if not intervals:
        raise ValueError("asset_status_sources_empty")
    boundaries = sorted({d for i in intervals for d in (i.effective_from, i.effective_to)})
    result = []
    blocked = False
    for start, stop in zip(boundaries, boundaries[1:], strict=False):
        active = [i for i in intervals if i.effective_from <= start < i.effective_to]
        if not active:
            continue
        flags = {
            (i.data_admitted, i.has_usable_market_data, i.is_tradable, i.quarantined)
            for i in active
        }
        if len(flags) != 1:
            raise ValueError(f"asset_status_source_conflict:{start}")
        admitted, usable, tradable, quarantined = flags.pop()
        if blocked and not quarantined and (admitted or usable or tradable):
            raise ValueError("asset_status_quarantine_recovery_requires_review")
        blocked |= quarantined
        observed = [i.observed_at for i in active if i.observed_at]
        result.append(
            AssetStatusInterval(
                start,
                stop,
                admitted,
                usable,
                tradable,
                quarantined,
                max(observed) if observed else None,
                tuple(sorted({reason for i in active for reason in i.reason_codes})),
            )
        )
    return tuple(result)


def canonical_intervals(intervals):
    """Merge adjacent identical facts including their actual availability time."""
    result = []
    for item in intervals:
        item = replace(item, reason_codes=tuple(sorted(set(item.reason_codes))))
        if (
            result
            and result[-1].effective_to == item.effective_from
            and replace(
                result[-1], effective_from=item.effective_from, effective_to=item.effective_to
            )
            == item
        ):
            result[-1] = replace(result[-1], effective_to=item.effective_to)
        else:
            result.append(item)
    return tuple(result)


def merge_status_facts(before, source):
    """Repeated confirmations do not move the first availability of identical facts.

    Keep the legacy decoder unchanged. Added reasons and new coverage retain their
    own knowledge time; an earlier evidence time is a material correction. Flag
    conflicts and unreviewed recovery are rejected by the existing policy first.
    """
    merged = merge_status_sources((before, source)) if before else source.intervals
    if before is None:
        merge_status_sources((source,))  # Also validate a first source's recovery policy.
        return canonical_intervals(merged)
    result = []
    for item in merged:
        active = [
            i
            for r in (before, source)
            for i in r.intervals
            if i.effective_from <= item.effective_from < i.effective_to
        ]
        # Only equivalent reason evidence can establish the same fact earlier.
        equivalent = [i for i in active if set(i.reason_codes) == set(item.reason_codes)]
        times = [i.observed_at for i in equivalent if i.observed_at is not None]
        if len(equivalent) == len(active) and times:
            item = replace(item, observed_at=min(times))
        result.append(item)
    return canonical_intervals(result)


class AssetStatusRepository:
    def __init__(self, engine):
        self.engine = engine

    def _read(self, c, security_sid, revision_id, *, pinned=None):
        # Follow immutable evidence links iteratively. New revisions store only
        # their own source, not an ever-growing copy of all prior documents.
        pending, seen, chain = revision_id, set(), []
        while pending is not None:
            if pending in seen:
                raise ValueError("asset_status_evidence_cycle")
            seen.add(pending)
            row = (
                pinned[0][pending]
                if pinned is not None
                else (
                    c.execute(
                        text(
                            "SELECT * FROM data.asset_status_revision WHERE "
                            "security_sid=:sid AND status_revision_id=:rid"
                        ),
                        dict(sid=security_sid, rid=pending),
                    )
                    .mappings()
                    .one()
                )
            )
            if row["security_sid"] != security_sid:
                raise ValueError("asset_status_identity_differs")
            doc = row["evidence_document"]
            if sha256_hexdigest(doc) != row["content_fingerprint"]:
                raise ValueError("asset_status_evidence_hash_mismatch")
            if doc["policy"] == "asset_status_admission_v1":
                local = tuple(_reference(d) for d in doc["sources"])
                expected = merge_status_sources(local)
                parent = None
            elif doc["policy"] in {
                "asset_status_admission_v2",
                "asset_status_recovery_v1",
                "asset_status_admission_v3",
            }:
                local = (_reference(doc["source"]),)
                expected = local[0].intervals
                parent = UUID(doc["parent_revision_id"]) if doc["parent_revision_id"] else None
            else:
                raise ValueError("asset_status_evidence_policy_unknown")
            rows = (
                pinned[1].get(pending, ())
                if pinned is not None
                else (
                    c.execute(
                        text(
                            "SELECT effective_from,effective_to,data_admitted,"
                            "has_usable_market_data,is_tradable,quarantined,"
                            "observed_at,reason_codes "
                            "FROM data.asset_status_interval WHERE status_revision_id=:rid "
                            "ORDER BY effective_from"
                        ),
                        dict(rid=pending),
                    )
                    .mappings()
                    .all()
                )
            )
            stored = tuple(
                AssetStatusInterval(**{**r, "reason_codes": tuple(r["reason_codes"])}) for r in rows
            )
            if expected != stored or any(x.security_sid != security_sid for x in local):
                raise ValueError("asset_status_intervals_differ_from_evidence")
            chain.append((row, local))
            pending = parent
        sources, prior_hash, known = [], None, None
        for row, local in reversed(chain):
            doc = row["evidence_document"]
            if (
                doc["policy"]
                in {
                    "asset_status_admission_v2",
                    "asset_status_recovery_v1",
                    "asset_status_admission_v3",
                }
                and doc["parent_fingerprint"] != prior_hash
            ):
                raise ValueError("asset_status_parent_fingerprint_mismatch")
            if doc["policy"] == "asset_status_recovery_v1":
                if sha256_hexdigest(doc["review_evidence"]) != local[0].source_fingerprint:
                    raise ValueError("asset_status_recovery_evidence_hash_mismatch")
                sources = list(local)
            elif doc["policy"] == "asset_status_admission_v3":
                sources = list(local)
            else:
                sources.extend(local)
            known = max([s.knowledge_cutoff for s in local] + ([known] if known else []))
            if row["knowledge_cutoff"] != known:
                raise ValueError("asset_status_knowledge_differs_from_evidence")
            prior_hash = row["content_fingerprint"]
        intervals = merge_status_sources(sources)
        head = chain[0][0]
        return AssetStatusReference(
            security_sid,
            "asset_status_revision_v1",
            revision_id,
            head["content_fingerprint"],
            known,
            intervals,
        ), tuple(sources)

    def reference(self, security_sid, *, revision_id=None):
        security_sid = UUID(str(security_sid))
        with self.engine.connect() as c:
            if revision_id is None:
                revision_id = c.scalar(
                    text(
                        "SELECT status_revision_id FROM data.asset_status_head "
                        "WHERE security_sid=:sid"
                    ),
                    dict(sid=security_sid),
                )
                if revision_id is None:
                    raise LookupError("asset_status_head_missing")
            return self._read(c, security_sid, revision_id)[0]

    def references(self, security_sids):
        """Batch immutable status chains; reuse the same hash and interval validator."""
        from collections import defaultdict

        ids = tuple(sorted({UUID(str(s)) for s in security_sids}, key=str))
        if not ids:
            return {}
        with (
            self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c,
            c.begin(),
        ):
            heads = dict(
                c.execute(
                    text(
                        "SELECT security_sid,status_revision_id FROM "
                        "data.asset_status_head WHERE security_sid=ANY(CAST(:ids AS uuid[]))"
                    ),
                    dict(ids=list(ids)),
                ).all()
            )
            revisions = list(
                c.execute(
                    text("""
                WITH RECURSIVE chain(status_revision_id) AS (
                    SELECT status_revision_id FROM data.asset_status_head
                    WHERE security_sid=ANY(CAST(:ids AS uuid[]))
                    UNION
                    SELECT CAST(r.evidence_document->>'parent_revision_id' AS uuid)
                    FROM chain c JOIN data.asset_status_revision r USING(status_revision_id)
                    WHERE r.evidence_document->>'parent_revision_id' IS NOT NULL
                ) SELECT r.* FROM chain c
                JOIN data.asset_status_revision r USING(status_revision_id)
            """),
                    dict(ids=list(ids)),
                ).mappings()
            )
            intervals = list(
                c.execute(
                    text(
                        "SELECT * FROM data.asset_status_interval "
                        "WHERE status_revision_id=ANY(CAST(:ids AS uuid[])) ORDER BY effective_from"
                    ),
                    dict(ids=[r["status_revision_id"] for r in revisions]),
                ).mappings()
            )
            by_revision = {r["status_revision_id"]: r for r in revisions}
            by_intervals = defaultdict(list)
            fields = {
                "effective_from",
                "effective_to",
                "data_admitted",
                "has_usable_market_data",
                "is_tradable",
                "quarantined",
                "observed_at",
                "reason_codes",
            }
            for row in intervals:
                by_intervals[row["status_revision_id"]].append(
                    {k: v for k, v in row.items() if k in fields}
                )
            return {
                sid: self._read(c, sid, heads[sid], pinned=(by_revision, by_intervals))[0]
                if sid in heads
                else None
                for sid in ids
            }

    def _reuse_saved_revision(self, c, sid, rid, fingerprint):
        # A restored older head can encounter an already saved descendant.
        # Validate that evidence before activating it; never insert a duplicate
        # or overwrite the immutable revision.
        exists = c.scalar(
            text(
                "SELECT EXISTS(SELECT 1 FROM data.asset_status_revision "
                "WHERE status_revision_id=:rid)"
            ),
            dict(rid=rid),
        )
        if not exists:
            return None
        saved = self._read(c, sid, rid)[0]
        if saved.source_fingerprint != fingerprint:
            raise ValueError("asset_status_saved_revision_conflict")
        c.execute(
            text(
                "INSERT INTO data.asset_status_head(security_sid,status_revision_id,generation) "
                "VALUES(:sid,:rid,1) ON CONFLICT(security_sid) DO UPDATE SET "
                "status_revision_id=excluded.status_revision_id,generation=data.asset_status_head.generation+1,"
                "updated_at=now()"
            ),
            dict(sid=sid, rid=rid),
        )
        return saved

    def _observe(self, c, source, rid):
        document = _document(source)
        c.execute(
            text(
                "INSERT INTO data.asset_status_observation(security_sid,source_revision_id,"
                "source_fingerprint,status_revision_id,observation_document) "
                "VALUES(:sid,:source,:fp,:rid,CAST(:doc AS jsonb)) "
                "ON CONFLICT(security_sid,source_revision_id) DO NOTHING"
            ),
            dict(
                sid=source.security_sid,
                source=source.source_revision_id,
                fp=source.source_fingerprint,
                rid=rid,
                doc=json.dumps(document),
            ),
        )
        stored = c.scalar(
            text(
                "SELECT observation_document FROM data.asset_status_observation "
                "WHERE security_sid=:sid AND source_revision_id=:source"
            ),
            dict(sid=source.security_sid, source=source.source_revision_id),
        )
        if stored != document:
            raise ValueError("asset_status_source_revision_changed")

    def adopt_legacy(self, pool, security_sid, *, expected_head):
        """Copy only small status evidence; no market files or pool membership.

        Caller pins the source release. Publication serializes by asset and checks
        the previously read head so stale proposals cannot erase newer evidence.
        """
        if self.engine.url.database != "style_rotation_v030_candidate":
            raise ValueError("asset_status_write_requires_candidate")
        source = legacy_status_reference(pool, security_sid)
        observation = source
        if not source.intervals:
            raise ValueError("asset_status_sources_empty")
        with self.engine.begin() as c:
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                dict(key=f"asset-status:{security_sid}"),
            )
            head = c.scalar(
                text(
                    "SELECT status_revision_id FROM data.asset_status_head WHERE security_sid=:sid"
                ),
                dict(sid=security_sid),
            )
            previous = ()
            old = None
            if head is not None:
                old, previous = self._read(c, security_sid, head)
                recorded = c.scalar(
                    text(
                        "SELECT observation_document FROM data.asset_status_observation "
                        "WHERE security_sid=:sid AND source_revision_id=:rid"
                    ),
                    dict(sid=security_sid, rid=observation.source_revision_id),
                )
                if recorded is not None:
                    if recorded != _document(observation):
                        raise ValueError("asset_status_source_revision_changed")
                    return old
                from style_rotation.data.status_recovery import mask_recovered_quarantine

                source = mask_recovered_quarantine(source, old)
                from style_rotation.data.reviewed_lifecycle import preserve_terminal_status
                source = preserve_terminal_status(source, old)
                if not source.intervals:
                    return old
                if source in previous:
                    return old
            if head != expected_head:
                raise ValueError("asset_status_head_changed")
            if any(s.source_revision_id == source.source_revision_id for s in previous):
                raise ValueError("asset_status_source_revision_changed")
            sources = tuple(sorted((*previous, source), key=lambda s: str(s.source_revision_id)))
            intervals = merge_status_facts(old, source)
            observed_doc = _document(observation)
            prior_observation = c.execute(
                text(
                    "SELECT observation_document FROM data.asset_status_observation "
                    "WHERE security_sid=:sid AND source_revision_id=:rid"
                ),
                dict(sid=security_sid, rid=source.source_revision_id),
            ).scalar()
            if prior_observation is not None and prior_observation != observed_doc:
                raise ValueError("asset_status_source_revision_changed")
            if old is not None and canonical_intervals(old.intervals) == intervals:
                self._observe(c, observation, old.source_revision_id)
                return old
            known = max(s.knowledge_cutoff for s in sources)
            # v3 stores the small merged computational state, not duplicated raw history.
            material = replace(source, intervals=intervals, knowledge_cutoff=known)
            document = dict(
                policy="asset_status_admission_v3",
                parent_revision_id=str(head) if head else None,
                parent_fingerprint=old.source_fingerprint if old else None,
                source=_document(material),
            )
            fingerprint = sha256_hexdigest(document)
            rid = uuid5(NAMESPACE_URL, f"asset-status:{security_sid}:{fingerprint}")
            known = max(s.knowledge_cutoff for s in sources)
            saved = self._reuse_saved_revision(c, security_sid, rid, fingerprint)
            if saved is not None:
                self._observe(c, observation, rid)
                return saved
            c.execute(
                text(
                    "INSERT INTO data.asset_status_revision "
                    "(status_revision_id,security_sid,content_fingerprint,"
                    "knowledge_cutoff,evidence_document) "
                    "VALUES(:rid,:sid,:fp,:known,CAST(:doc AS jsonb))"
                ),
                dict(
                    rid=rid, sid=security_sid, fp=fingerprint, known=known, doc=json.dumps(document)
                ),
            )
            for i in intervals:
                c.execute(
                    text(
                        "INSERT INTO data.asset_status_interval "
                        "(status_revision_id,effective_from,effective_to,data_admitted,has_usable_market_data,"
                        "is_tradable,quarantined,observed_at,reason_codes) VALUES "
                        "(:rid,:start,:stop,:admitted,:usable,:tradable,"
                        ":quarantined,:observed,CAST(:reasons AS jsonb))"
                    ),
                    dict(
                        rid=rid,
                        start=i.effective_from,
                        stop=i.effective_to,
                        admitted=i.data_admitted,
                        usable=i.has_usable_market_data,
                        tradable=i.is_tradable,
                        quarantined=i.quarantined,
                        observed=i.observed_at,
                        reasons=json.dumps(i.reason_codes),
                    ),
                )
            c.execute(
                text(
                    "INSERT INTO data.asset_status_head"
                    "(security_sid,status_revision_id,generation) "
                    "VALUES(:sid,:rid,1) ON CONFLICT(security_sid) DO UPDATE SET "
                    "status_revision_id=excluded.status_revision_id,generation=data.asset_status_head.generation+1,"
                    "updated_at=now()"
                ),
                dict(sid=security_sid, rid=rid),
            )
            self._observe(c, observation, rid)
            return AssetStatusReference(
                security_sid, "asset_status_revision_v1", rid, fingerprint, known, intervals
            )

    def publish_recovery(self, before, source, evidence):
        if self.engine.url.database != "style_rotation_v030_candidate":
            raise ValueError("asset_recovery_requires_candidate")
        if (
            source.security_sid != before.security_sid
            or sha256_hexdigest(evidence) != source.source_fingerprint
            or evidence["previous_status"] != _document(before)
        ):
            raise ValueError("asset_recovery_evidence_mismatch")
        doc = dict(
            policy="asset_status_recovery_v1",
            parent_revision_id=str(before.source_revision_id),
            parent_fingerprint=before.source_fingerprint,
            source=_document(source),
            review_evidence=evidence,
        )
        fp = sha256_hexdigest(doc)
        rid = uuid5(NAMESPACE_URL, f"asset-status:{source.security_sid}:{fp}")
        with self.engine.begin() as c:
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                dict(key=f"asset-status:{source.security_sid}"),
            )
            head = c.scalar(
                text(
                    "SELECT status_revision_id FROM data.asset_status_head WHERE security_sid=:sid"
                ),
                dict(sid=source.security_sid),
            )
            if head == rid:
                return self._read(c, source.security_sid, rid)[0]
            if head != before.source_revision_id:
                raise ValueError("asset_recovery_head_changed")
            saved = self._reuse_saved_revision(c, source.security_sid, rid, fp)
            if saved is not None:
                return saved
            c.execute(
                text(
                    "INSERT INTO data.asset_status_revision "
                    "(status_revision_id,security_sid,content_fingerprint,"
                    "knowledge_cutoff,evidence_document) "
                    "VALUES(:rid,:sid,:fp,:known,CAST(:doc AS jsonb))"
                ),
                dict(
                    rid=rid,
                    sid=source.security_sid,
                    fp=fp,
                    known=source.knowledge_cutoff,
                    doc=json.dumps(doc),
                ),
            )
            for i in source.intervals:
                c.execute(
                    text(
                        "INSERT INTO data.asset_status_interval "
                        "(status_revision_id,effective_from,effective_to,data_admitted,has_usable_market_data,"
                        "is_tradable,quarantined,observed_at,reason_codes) VALUES "
                        "(:rid,:start,:stop,:admitted,:usable,:tradable,"
                        ":frozen,:observed,CAST(:reasons AS jsonb))"
                    ),
                    dict(
                        rid=rid,
                        start=i.effective_from,
                        stop=i.effective_to,
                        admitted=i.data_admitted,
                        usable=i.has_usable_market_data,
                        tradable=i.is_tradable,
                        frozen=i.quarantined,
                        observed=i.observed_at,
                        reasons=json.dumps(i.reason_codes),
                    ),
                )
            c.execute(
                text(
                    "UPDATE data.asset_status_head SET status_revision_id=:rid,"
                    "generation=generation+1,updated_at=now() WHERE security_sid=:sid"
                ),
                dict(rid=rid, sid=source.security_sid),
            )
            return self._read(c, source.security_sid, rid)[0]


def adopt_status_pool(engine, pool):
    """Automatic accepted-source bridge; local conflicts do not mask other assets.

    Only policy rejections are returned as explicit review items. Database and
    evidence-integrity failures propagate so the worker retries instead of lying
    about successful ingestion.
    """
    repository = AssetStatusRepository(engine)
    counts = dict(published=0, reused=0, review_required=[])
    for sid in sorted({s.security_sid for s in pool.asset_states}, key=str):
        try:
            prior = repository.reference(sid)
        except LookupError as error:
            if error.args != ("asset_status_head_missing",):
                raise
            prior = None
        try:
            current = repository.adopt_legacy(
                pool, sid, expected_head=prior.source_revision_id if prior else None
            )
        except ValueError as error:
            if str(error).split(":", 1)[0] not in {
                "asset_status_source_conflict",
                "asset_status_quarantine_recovery_requires_review",
                "asset_status_sources_empty",
            }:
                raise
            counts["review_required"].append(dict(security_sid=str(sid), reason=str(error)))
            continue
        counts["reused" if prior == current else "published"] += 1
    return counts
