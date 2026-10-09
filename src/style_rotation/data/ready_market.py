"""Publish-side immutable market projections; consumers never assemble source history."""

import json
import os
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import pandas as pd
from sqlalchemy import text

from style_rotation.core.canonical import canonicalize, sha256_hexdigest
from style_rotation.data.baseline import DatasetAssessment, RevisionInput, V024BaselineRepository
from style_rotation.data.revision.contracts import publish_dataset_revision
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.data.revision.reader import DatasetReadRequest

POLICY = "ready_asset_market.v1"
COORDINATE = "verified_listing_history_total_return_v1"
CLEANING = sha256_hexdigest(dict(policy=POLICY, coordinate=COORDINATE))


def identity(reference):
    # Query end/time do not create new full-history projections. Source knowledge
    # and every actual alias/transition remain in the immutable references.
    return dict(
        schema=POLICY,
        coordinate=COORDINATE,
        security_sid=reference.security_sid,
        parts=reference.parts,
        identities=reference.identities,
        transitions=reference.listing_transitions,
        **({"distributions": reference.distributions} if reference.distributions else {}),
    )


def key_for(reference):
    return sha256_hexdigest(identity(reference))


def _path(service, key):
    return service.data_root / "ready-market" / "index" / (key + ".json")


def _atomic_json(path, document):
    import tempfile

    payload = json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.stem + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def ready_document(service, reference, *, _document=None, _registered=None, _key=None):
    key = _key or key_for(reference)
    try:
        document = (
            _document if _document is not None else json.loads(_path(service, key).read_bytes())
        )
    except FileNotFoundError as error:
        raise LookupError("asset_history_not_ready:" + key) from error
    if (
        document.get("schema") != POLICY
        or document.get("input_fingerprint") != key
        or document.get("source") != canonicalize(identity(reference))
    ):
        raise ValueError("ready_market_source_identity_differs")
    if _registered is not None:
        recorded = _registered.get(document["dataset_revision_id"])
    else:
        with service.engine.connect() as c:
            recorded = c.execute(
                text(
                    "SELECT r.generation_fingerprint,r.cleaning_fingerprint,"
                    "r.revision_fingerprint,r.coverage_start,r.coverage_end,r.row_count "
                    "FROM data.dataset_revision r "
                    "JOIN data.dataset_object_locator l USING(dataset_revision_id) "
                    "JOIN data.dataset_quality_assessment q USING(dataset_revision_id) "
                    "WHERE r.dataset_revision_id=:id AND q.admission_status='passed' "
                    "AND q.blocker_count=0"
                ),
                dict(id=document["dataset_revision_id"]),
            ).first()
    if recorded is None or tuple(recorded) != (
        key,
        CLEANING,
        document["revision_fingerprint"],
        date.fromisoformat(document["coverage_start"]),
        date.fromisoformat(document["coverage_end"]),
        document["row_count"],
    ):
        raise ValueError("ready_market_registration_differs")
    return document


def verify_ready(service, reference):
    doc = ready_document(service, reference)
    service.reader.verify_slice(
        dataset_revision_id=UUID(doc["dataset_revision_id"]),
        revision_fingerprint=doc["revision_fingerprint"],
        data_root=service.data_root,
        request=DatasetReadRequest(),
    )
    return doc


def read_ready(service, reference, *, start=None, end=None, columns=None):
    doc = ready_document(service, reference)
    finish = min(reference.as_of, end or reference.as_of)
    if start is not None and finish < start:
        raise ValueError("ready_market_window_reversed")
    required = ("security_sid", "listing_sid", "session_date")
    projected = None if columns is None else tuple(dict.fromkeys((*columns, *required)))
    first = max(start or date.min, date.fromisoformat(doc["coverage_start"]))
    finish = min(finish, date.fromisoformat(doc["coverage_end"]))
    if first > finish:
        empty = pd.DataFrame(columns=list(columns) if columns is not None else doc["columns"])
        if "session_date" in empty:
            empty["session_date"] = pd.to_datetime(empty.session_date)
        return empty
    frame = service.reader.read(
        dataset_revision_id=UUID(doc["dataset_revision_id"]),
        revision_fingerprint=doc["revision_fingerprint"],
        data_root=service.data_root,
        request=DatasetReadRequest(start=first, end=finish, columns=projected),
    ).frame
    if not frame.empty and set(frame.security_sid.astype(str)) != {str(reference.security_sid)}:
        raise ValueError("ready_market_security_differs")
    return frame if columns is None else frame.loc[:, list(columns)]


def prepare_security(service, reference, *, _source_frame=None):
    """Explicit maintenance only. Publish files, registration, quality, then ready marker."""
    from style_rotation.data.ingestion.research import register_location
    from style_rotation.data.security_history import read_security_history

    service._candidate()
    if not service.historical_assembly:
        raise ValueError("ready_market_requires_maintenance_reader")
    key = key_for(reference)
    with service.engine.connect() as lock:
        lock.execute(
            text("SELECT pg_advisory_lock(hashtextextended(:key,0))"),
            dict(key="ready-market:" + key),
        )
        lock.commit()
        try:
            try:
                verify_ready(service, reference)
                return dict(status="reused", key=key)
            except LookupError:
                pass
            frame = (
                read_security_history(service, replace(reference, as_of=date.max))
                if _source_frame is None
                else _source_frame
            )
            if frame.empty or frame.duplicated(["listing_sid", "session_date"]).any():
                raise ValueError("ready_market_empty_or_duplicate")
            sources = {
                (r.dataset_revision_id, r.revision_fingerprint)
                for part in reference.parts
                for r in (*part.history, part)
            }
            with service.engine.connect() as c:
                template = (
                    c.execute(
                        text(
                            "SELECT dataset_key,schema_fingerprint FROM "
                            "data.dataset_revision WHERE dataset_revision_id=:id"
                        ),
                        dict(id=reference.parts[0].dataset_revision_id),
                    )
                    .mappings()
                    .one()
                )
            root = service.data_root / "ready-market"
            from style_rotation.data.revision.contracts import load_dataset_revision_manifest

            previous_path = (
                root
                / "latest"
                / (
                    str(reference.security_sid)
                    + "-"
                    + sha256_hexdigest(tuple(str(p.listing_sid) for p in reference.parts))
                    + ".json"
                )
            )
            parent = None
            if previous_path.exists():
                previous = json.loads(previous_path.read_bytes())
                manifest_path = root / "manifests" / (previous["revision_fingerprint"] + ".json")
                parent = load_dataset_revision_manifest(manifest_path)
                if parent.dataset_key != template["dataset_key"]:
                    parent = None
            manifest = publish_dataset_revision(
                object_root=root / "objects",
                manifest_root=root / "manifests",
                dataset_key=template["dataset_key"],
                domain="market_daily_bar",
                subject_identity="listing_sid",
                time_axis="session_date",
                frame=frame.set_index(["listing_sid", "session_date"]),
                generation_fingerprint=key,
                schema_fingerprint=template["schema_fingerprint"],
                cleaning_version_fingerprint=CLEANING,
                parent=parent,
                reuse_unchanged_partitions=True,
                source_identity_by_subject={
                    str(s): tuple(sorted(fp for _, fp in sources))
                    for s in frame.listing_sid.unique()
                },
            )
            quality = assess_dataset_revision(manifest=manifest, frame=frame)
            if quality.blocker_count:
                raise ValueError(
                    "ready_market_quality_blocked:"
                    + ",".join(
                        sorted({f.reason_code for f in quality.findings if f.severity == "blocker"})
                    )
                )
            inputs = [
                RevisionInput("dataset_revision", rid, fp, "source_history", i)
                for i, (rid, fp) in enumerate(sorted(sources, key=lambda s: str(s[0])))
            ]
            repository = V024BaselineRepository(service.engine)
            known = max(
                r.knowledge_cutoff_at for part in reference.parts for r in (*part.history, part)
            )
            revision = repository.publish_dataset_revision(
                manifest, knowledge_cutoff_at=known, inputs=tuple(inputs)
            )
            register_location(
                service.engine,
                service.data_root,
                revision,
                manifest.revision_fingerprint,
                root / "manifests" / (manifest.revision_fingerprint + ".json"),
            )
            quality_id = uuid5(
                NAMESPACE_URL, "ready-market-quality:" + manifest.revision_fingerprint
            )
            repository.record_dataset_assessment(
                DatasetAssessment(
                    quality_id,
                    revision,
                    "research_backtest",
                    POLICY,
                    key,
                    "passed",
                    0,
                    {"quality": asdict(quality)},
                    {
                        "source_reference": canonicalize(identity(reference)),
                        "coordinate": COORDINATE,
                    },
                    datetime.now(UTC),
                )
            )
            document = dict(
                schema=POLICY,
                input_fingerprint=key,
                source=canonicalize(identity(reference)),
                dataset_revision_id=str(revision),
                revision_fingerprint=manifest.revision_fingerprint,
                security_sid=str(reference.security_sid),
                listing_sids=sorted(set(frame.listing_sid.astype(str))),
                coordinate=COORDINATE,
                coverage_start=str(manifest.coverage_start),
                coverage_end=str(manifest.coverage_end),
                columns=list(frame.columns),
                row_count=len(frame),
                quality_assessment_id=str(quality_id),
                partitions=[
                    dict(
                        path=(Path("ready-market/objects") / p.relative_object_path).as_posix(),
                        sha256=p.payload_hash,
                        bytes=p.byte_count,
                        start=str(p.coverage_start),
                        end=str(p.coverage_end),
                    )
                    for p in manifest.partitions
                ],
            )
            service.reader.verify_slice(
                dataset_revision_id=revision,
                revision_fingerprint=manifest.revision_fingerprint,
                data_root=service.data_root,
                request=DatasetReadRequest(),
            )
            _atomic_json(_path(service, key), document)
            _atomic_json(previous_path, {"revision_fingerprint": manifest.revision_fingerprint})
            return dict(
                status="published", key=key, rows=len(frame), partitions=len(manifest.partitions)
            )
        finally:
            lock.execute(
                text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"),
                dict(key="ready-market:" + key),
            )


def preparation_references(service, *, known_at=None, security_sids=None):
    """All source heads plus historical identity-boundary variants, no market payloads."""
    from style_rotation.data.security_history import SecurityHistoryReference

    known = known_at or datetime.now(UTC)
    with service.engine.connect() as c:
        heads = list(
            c.execute(
                text(
                    "SELECT l.security_sid,l.listing_sid FROM "
                    "data.asset_dimension_head h JOIN catalog.listing l USING(listing_sid) "
                    "WHERE h.dimension_key='market_daily_bar' ORDER BY l.security_sid,l.listing_sid"
                )
            )
        )
        links = list(
            c.execute(
                text(
                    "SELECT canonical_security_sid,effective_from,effective_to "
                    "FROM catalog.security_identity_resolution WHERE known_at<=:known"
                ),
                dict(known=known),
            )
        )
        transfers = list(
            c.execute(
                text(
                    "SELECT security_sid,effective_from FROM "
                    "catalog.listing_transition WHERE known_at<=:known"
                ),
                dict(known=known),
            )
        )
    result = {}
    selected = None if security_sids is None else set(security_sids)
    if selected:
        with service.engine.connect() as c:
            children = c.execute(text("""WITH RECURSIVE family(sid) AS (
                SELECT unnest(CAST(:ids AS uuid[])) UNION
                SELECT r.child_security_sid FROM family f
                JOIN data.security_distribution_revision r ON r.parent_security_sid=f.sid
                JOIN data.security_distribution_head h USING(event_key,revision_id)
                WHERE r.effective_session<=:day
            ) SELECT sid FROM family"""),dict(ids=list(selected),day=known.date())).scalars()
            selected.update(children)
    boundaries = {sid: {known.date()} for sid, _ in heads if selected is None or sid in selected}
    for sid, *days in [*links, *transfers]:
        if selected is not None and sid not in selected:
            continue
        for day in days:
            if day is not None and day <= known.date():
                boundaries.setdefault(sid, {known.date()}).update((day, day - timedelta(days=1)))
    grouped = {}
    for sid, days in boundaries.items():
        for day in days:
            grouped.setdefault(day, []).append(sid)
    from style_rotation.data.security_history import pin_security_histories

    blocked = {}
    for day, sids in grouped.items():
        for ref in pin_security_histories(
            service, sids, as_of=day, known_at=known, _collect_errors=blocked
        ).values():
            if ref is not None:
                result[key_for(ref)] = ref
                for part in ref.parts:
                    native = SecurityHistoryReference(
                        part.security_sid, known.date(), known, (part,), ()
                    )
                    result[key_for(native)] = native
    service.preparation_blocked = [
        dict(security_sid=str(sid), as_of=str(day), reason=reason)
        for (sid, day), reason in blocked.items()
    ]
    return tuple(result[k] for k in sorted(result))


def _verified_batch(service, references):
    """One registration query, then file identities for already fully verified histories."""
    import time
    from collections import OrderedDict

    from style_rotation.runtime.integrity import file_identity

    documents = {}
    for ref in references:
        key = key_for(ref)
        path = _path(service, key)
        if path.is_file():
            documents[key] = (ref, json.loads(path.read_bytes()))
    if not documents:
        return set()
    with service.engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT r.dataset_revision_id,r.generation_fingerprint,r.cleaning_fingerprint,"
                "r.revision_fingerprint,r.coverage_start,r.coverage_end,r.row_count "
                "FROM data.dataset_revision r "
                "JOIN data.dataset_object_locator l USING(dataset_revision_id) "
                "JOIN data.dataset_quality_assessment q USING(dataset_revision_id) "
                "WHERE r.dataset_revision_id=ANY(:ids) "
                "AND q.admission_status='passed' AND q.blocker_count=0"
            ),
            dict(ids=[UUID(d["dataset_revision_id"]) for _, d in documents.values()]),
        )
        registered = {str(r[0]): tuple(r[1:]) for r in rows}
    cache = getattr(service, "_ready_verifications", None)
    if cache is None:
        service._ready_verifications = cache = OrderedDict()
    now = time.monotonic()
    verified = set()
    from style_rotation.runtime.integrity import confined, confined_inventory

    relatives = {}
    for key, (_, doc) in documents.items():
        relatives[key] = [
            f"ready-market/index/{key}.json",
            f"ready-market/manifests/{doc['revision_fingerprint']}.json",
            *(p["path"] for p in doc["partitions"]),
        ]
    inventory = confined_inventory(
        service.data_root, [p for values in relatives.values() for p in values]
    )
    for key, (ref, doc) in documents.items():
        ready_document(service, ref, _document=doc, _registered=registered, _key=key)
        paths = [inventory[p][0] for p in relatives[key]]
        identities = [inventory[p][1] for p in relatives[key]]
        signature = tuple(identities)
        cached = cache.get(key)
        if cached is None or cached[0] != signature or now - cached[1] >= 3600:
            from style_rotation.data.revision.contracts import load_dataset_revision_manifest

            manifest = load_dataset_revision_manifest(paths[1])
            expected = [
                (
                    str(Path("ready-market/objects") / p.relative_object_path).replace("\\", "/"),
                    p.payload_hash,
                    p.byte_count,
                )
                for p in manifest.partitions
            ]
            actual = [(p["path"], p["sha256"], p["bytes"]) for p in doc["partitions"]]
            if actual != expected:
                raise ValueError("ready_partition_inventory_differs")
            verify_ready(service, ref)
            if cached is not None and now - cached[1] >= 3600:
                from style_rotation.runtime.integrity import FILES

                for part in doc["partitions"]:
                    FILES.verify(
                        confined(service.data_root, part["path"]),
                        part["sha256"],
                        size=part["bytes"],
                        force=True,
                    )
            # Fail if files moved while complete verification was in progress.
            if tuple(file_identity(path) for path in paths) != signature:
                raise ValueError("ready_files_changed_during_verification")
            cache[key] = (signature, now)
        cache.move_to_end(key)
        while len(cache) > 4096:
            cache.popitem(last=False)
        verified.add(key)
    return verified


def verify_ready_many(service, references):
    verified = _verified_batch(service, references)
    if len(verified) != len({key_for(r) for r in references}):
        raise LookupError("asset_history_not_ready")


def prepare_pending(service, references):
    verified = _verified_batch(service, references)
    counts = dict(published=0, reused=0, blocked=getattr(service, "preparation_blocked", []))
    missing = {}
    for ref in references:
        key = key_for(ref)
        if key in verified:
            counts["reused"] += 1
        else:
            missing[key] = ref
    # Shared parent source partitions are read once per bounded group, rather
    # than once for every security. The usual source/coordinate checks still run.
    expanded = tuple(replace(ref, as_of=date.max) for ref in missing.values())
    for ref, frame in service.iter_security_frames(expanded):
        original = missing[key_for(ref)]
        result = prepare_security(service, original, _source_frame=frame)
        counts[result["status"]] += 1
    return counts


def all_ready(service, references):
    try:
        return len(_verified_batch(service, references)) == len(references)
    except (LookupError, ValueError, FileNotFoundError):
        return False
