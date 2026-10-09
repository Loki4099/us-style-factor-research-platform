"""Asset-owned inputs. Consumer purpose is deliberately absent from this API.

Legacy dataset files can be adopted without copying bytes. Completed consumers
keep the returned immutable reference; only a new run resolves the current head.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.member_repair import canonical_security
from style_rotation.data.revision.reader import DatasetReadRequest, DatasetRevisionReader


@dataclass(frozen=True)
class AssetHistoryPart:
    dataset_revision_id: UUID
    revision_fingerprint: str
    knowledge_cutoff_at: datetime


@dataclass(frozen=True)
class AssetDataReference:
    security_sid: UUID
    listing_sid: UUID
    dimension_key: str
    dataset_revision_id: UUID
    revision_fingerprint: str
    knowledge_cutoff_at: datetime
    history: tuple[AssetHistoryPart, ...] = ()


def compare_membership(left, right, start, end, *, identity_links=(), known_at=None):
    """Compare every effective segment, not just the latest member count."""
    if end < start:
        raise ValueError("membership_window_reversed")
    if identity_links and known_at is None:
        raise ValueError("identity_knowledge_cutoff_required")
    stop = end + timedelta(days=1)
    boundaries = {start, stop}
    for rows in (left, right):
        for row in rows:
            for day in (row["effective_from"], row["effective_to"]):
                if day is not None and start < day < stop:
                    boundaries.add(day)
    for link in identity_links:
        for day in (link["effective_from"], link["effective_to"]):
            if day is not None and start < day < stop:
                boundaries.add(day)
    days = sorted(boundaries)
    differences = []
    for begin, finish in zip(days[:-1], days[1:], strict=True):
        sets = []
        for rows in (left, right):
            active = [
                canonical_security(r["security_sid"], begin, identity_links, known_at=known_at)
                for r in rows
                if r["effective_from"] <= begin
                and (r["effective_to"] is None or begin < r["effective_to"])
            ]
            if len(set(active)) != len(active):
                raise ValueError("overlapping_membership_intervals")
            sets.append(set(active))
        if sets[0] != sets[1]:
            differences.append(
                dict(
                    start=str(begin),
                    end_exclusive=str(finish),
                    left_only=sorted(sets[0] - sets[1]),
                    right_only=sorted(sets[1] - sets[0]),
                )
            )
    return differences


class UnifiedAssetData:
    def __init__(self, engine, data_root: Path, *, historical_assembly=False):
        self.engine = engine
        self.historical_assembly = historical_assembly
        self.data_root = data_root
        from collections import OrderedDict
        from threading import RLock

        self._security_frames = OrderedDict()
        self._security_frame_bytes = 0
        self._availability_cache = OrderedDict()
        self._availability_cache_bytes = 0
        self._availability_lock = RLock()
        self.reader = DatasetRevisionReader(
            engine,
            data_contract_sha256=current_contract_component_sha256("data_contracts"),
            maximum_payload_bytes=256 * 1024 * 1024,
            maximum_verified_objects=8192,
        )

    def _candidate(self):
        if self.engine.url.database != "style_rotation_v030_candidate":
            raise ValueError("unified_asset_write_requires_candidate")

    def asset_identities(self, security_sids):
        from style_rotation.data.asset_selection import read_asset_identities

        self._candidate()
        return read_asset_identities(self.engine, security_sids)

    def reference(self, listing_sid, dimension_key, *, revision_id=None):
        if dimension_key != "market_daily_bar":
            raise ValueError("asset_dimension_not_implemented")
        if revision_id is None:
            from style_rotation.data.listing_identity import canonical_listing

            listing_sid = canonical_listing(self.engine, listing_sid)
        with self.engine.connect() as c:
            if revision_id is None:
                revision_id = c.scalar(
                    text(
                        "SELECT dataset_revision_id FROM data.asset_dimension_head "
                        "WHERE listing_sid=:listing AND dimension_key=:dimension"
                    ),
                    dict(listing=listing_sid, dimension=dimension_key),
                )
            if revision_id is None:
                raise LookupError("unified_asset_head_missing")
            row = (
                c.execute(
                    text(
                        "SELECT r.dataset_revision_id,r.revision_fingerprint,"
                        "r.knowledge_cutoff_at, "
                        "l.security_sid FROM data.dataset_revision r CROSS JOIN catalog.listing l "
                        "WHERE r.dataset_revision_id=:revision AND l.listing_sid=:listing"
                    ),
                    dict(revision=revision_id, listing=listing_sid),
                )
                .mappings()
                .one()
            )
            history = []
            seen = {row["dataset_revision_id"]}
            current = row["dataset_revision_id"]
            while True:
                parent = (
                    c.execute(
                        text(
                            "SELECT r.dataset_revision_id,r.revision_fingerprint,"
                            "r.knowledge_cutoff_at "
                            "FROM data.asset_history_link l JOIN data.dataset_revision r "
                            "ON r.dataset_revision_id=l.parent_dataset_revision_id "
                            "WHERE l.listing_sid=:listing AND l.dimension_key=:dimension "
                            "AND l.dataset_revision_id=:revision"
                        ),
                        dict(listing=listing_sid, dimension=dimension_key, revision=current),
                    )
                    .mappings()
                    .first()
                )
                if parent is None:
                    break
                current = parent["dataset_revision_id"]
                if current in seen:
                    raise ValueError("asset_history_cycle")
                seen.add(current)
                history.append(AssetHistoryPart(**parent))
        return AssetDataReference(
            listing_sid=listing_sid,
            dimension_key=dimension_key,
            history=tuple(reversed(history)),
            **row,
        )

    def read(self, reference, *, start=None, end=None):
        if not self.historical_assembly:
            from datetime import date

            from style_rotation.data.ready_market import read_ready
            from style_rotation.data.security_history import SecurityHistoryReference

            security = SecurityHistoryReference(
                reference.security_sid,
                end or date.max,
                reference.knowledge_cutoff_at,
                (reference,),
                (),
            )
            return read_ready(self, security, start=start, end=end)
        return self._read_source_history(reference, start=start, end=end)

    def _read_source_history(self, reference, *, start=None, end=None):
        if reference.history:
            from dataclasses import replace

            from style_rotation.data.market_history import extend_listing_history

            frames = []
            for part in (
                *reference.history,
                AssetHistoryPart(
                    reference.dataset_revision_id,
                    reference.revision_fingerprint,
                    reference.knowledge_cutoff_at,
                ),
            ):
                frame = self.read(
                    replace(
                        reference,
                        dataset_revision_id=part.dataset_revision_id,
                        revision_fingerprint=part.revision_fingerprint,
                        knowledge_cutoff_at=part.knowledge_cutoff_at,
                        history=(),
                    )
                )
                frame["source_dataset_revision_id"] = str(part.dataset_revision_id)
                frames.append(frame)
            result = frames[0]
            for frame in frames[1:]:
                result = extend_listing_history(result, frame)
            days = result.session_date
            if start is not None:
                result = result.loc[days.dt.date >= start]
            if end is not None:
                result = result.loc[result.session_date.dt.date <= end]
            return result.reset_index(drop=True)
        result = self.reader.read(
            dataset_revision_id=reference.dataset_revision_id,
            revision_fingerprint=reference.revision_fingerprint,
            data_root=self.data_root,
            request=DatasetReadRequest(
                start=start, end=end, subject_keys=(str(reference.listing_sid),)
            ),
        ).frame
        required = {"listing_sid", "security_sid", "session_date", "close_as_traded"}
        if result.empty or not required.issubset(result.columns):
            raise ValueError("asset_dimension_empty_or_wrong_schema")
        if set(result.listing_sid.astype(str)) != {str(reference.listing_sid)} or set(
            result.security_sid.astype(str)
        ) != {str(reference.security_sid)}:
            raise ValueError("asset_dimension_identity_conflict")
        return result

    def security_references(self, security_sids, *, as_of, known_at):
        from style_rotation.data.security_history import pin_security_histories

        return pin_security_histories(self, security_sids, as_of=as_of, known_at=known_at)

    def security_reference(self, security_sid, *, as_of, known_at):
        from style_rotation.data.security_history import pin_security_history

        return pin_security_history(self, security_sid, as_of=as_of, known_at=known_at)

    def availability_read(self, reference, *, sessions):
        from style_rotation.data.asset_availability import read_availability

        if not sessions or sessions != tuple(sorted(set(sessions))):
            raise ValueError("asset_availability_sessions_not_canonical")
        key = reference.fingerprint
        with self._availability_lock:
            cached = self._availability_cache.get(key)
            if cached is not None:
                self._availability_cache.move_to_end(key)
        if cached is not None and set(sessions).issubset(cached[2]):
            if reference.price is not None:
                self._verify_security_files(reference.price)
            from style_rotation.data.asset_availability import slice_availability

            return slice_availability(cached[0], sessions=sessions)
        result = read_availability(self, reference, sessions=sessions, _cache=False)
        return self._remember_availability(reference, result, sessions)

    def _remember_availability(self, reference, result, sessions):
        key = reference.fingerprint
        # All returned dates refer to the shared requested session tuple.
        # Count references conservatively without charging five new date objects.
        size = 1024 + 16 * (
            len(sessions)
            + sum(
                len(days)
                for days in (
                    result.valid_price_sessions,
                    result.unknown_trading_sessions,
                    result.quarantined_sessions,
                    result.availability.usable_sessions,
                    result.availability.tradable_sessions,
                )
            )
        )
        maximum = 512 * 1024 * 1024
        if size <= maximum:
            with self._availability_lock:
                previous = self._availability_cache.pop(key, None)
                if previous is not None:
                    self._availability_cache_bytes -= previous[1]
                self._availability_cache[key] = (result, size, sessions)
                self._availability_cache_bytes += size
                while self._availability_cache_bytes > maximum:
                    _, (_, removed, _) = self._availability_cache.popitem(last=False)
                    self._availability_cache_bytes -= removed
        return result

    def availability_many(self, references, *, sessions):
        from types import SimpleNamespace

        from style_rotation.data.asset_availability import read_availability

        if not sessions or sessions != tuple(sorted(set(sessions))):
            raise ValueError("asset_availability_sessions_not_canonical")
        references = tuple(references)
        results, prices, cached_values = {}, {}, {}
        requested = frozenset(sessions)
        for reference in references:
            key = reference.fingerprint
            with self._availability_lock:
                cached = self._availability_cache.get(key)
            if cached is not None and requested.issubset(cached[2]):
                cached_values[key] = (reference, cached[0], cached[2])
            elif reference.price is None:
                result = read_availability(self, reference, sessions=sessions, _cache=False)
                results[key] = self._remember_availability(reference, result, sessions)
            else:
                prices.setdefault(reference.price.fingerprint, []).append(reference)
        if cached_values:
            from style_rotation.data.asset_availability import slice_availability

            self._verify_security_files_many(
                tuple(ref.price for ref, _, _ in cached_values.values() if ref.price is not None)
            )
            results.update(
                (key, value if sessions == axis else slice_availability(value, sessions=sessions))
                for key, (_, value, axis) in cached_values.items()
            )
        for price, frame in self.iter_security_frames(
            tuple(items[0].price for items in prices.values()),
            start=sessions[0],
            end=sessions[-1],
            columns=("security_sid", "session_date", "close_adj", "close_as_traded"),
        ):
            local = SimpleNamespace(read_security=lambda ref, value=frame: value)
            for reference in prices[price.fingerprint]:
                result = read_availability(local, reference, sessions=sessions, _cache=False)
                results[reference.fingerprint] = self._remember_availability(
                    reference, result, sessions
                )
        return tuple(results[reference.fingerprint] for reference in references)

    def _verify_security_files_many(self, references):
        if not references:
            return
        if self.historical_assembly:
            for reference in references:
                self._verify_security_files(reference)
            return
        from style_rotation.data.ready_market import verify_ready_many

        verify_ready_many(self, references)

    def _verify_security_files(self, reference):
        if not self.historical_assembly:
            from style_rotation.data.ready_market import verify_ready

            verify_ready(self, reference)
            return
        for part in reference.parts:
            for revision in (*part.history, part):
                self.reader.verify_slice(
                    dataset_revision_id=revision.dataset_revision_id,
                    revision_fingerprint=revision.revision_fingerprint,
                    data_root=self.data_root,
                    request=DatasetReadRequest(subject_keys=(str(part.listing_sid),)),
                )

    def read_security_window(self, reference, *, start, end):
        return self.read_security(reference, start=start, end=end)

    def read_security(self, reference, *, start=None, end=None, columns=None):
        if not self.historical_assembly:
            from style_rotation.data.ready_market import read_ready

            return read_ready(self, reference, start=start, end=end, columns=columns)
        from style_rotation.data.security_history import read_security_history

        key = sha256_hexdigest(reference)
        with self._availability_lock:
            cached = self._security_frames.get(key)
            if cached is not None:
                self._security_frames.move_to_end(key)
        if cached is not None:
            self._verify_security_files(reference)
            return cached[0].copy(deep=True)
        result = read_security_history(self, reference)
        size = int(result.memory_usage(deep=True).sum())
        maximum = 512 * 1024 * 1024
        if size <= maximum:
            with self._availability_lock:
                previous = self._security_frames.pop(key, None)
                if previous is not None:
                    self._security_frame_bytes -= previous[1]
                self._security_frames[key] = (result.copy(deep=True), size)
                self._security_frame_bytes += size
                while self._security_frame_bytes > maximum:
                    _, (_, removed) = self._security_frames.popitem(last=False)
                    self._security_frame_bytes -= removed
        return result

    def iter_security_frames(
        self, references, *, batch_size=32, start=None, end=None, columns=None
    ):
        """Read bounded groups through the same verified history assembly path."""
        if not self.historical_assembly:
            if batch_size < 1:
                raise ValueError("security_batch_size_must_be_positive")
            for reference in references:
                yield (
                    reference,
                    self.read_security(reference, start=start, end=end, columns=columns),
                )
            return
        from copy import copy
        from types import SimpleNamespace

        from style_rotation.data.security_history import read_security_history

        if batch_size < 1:
            raise ValueError("security_batch_size_must_be_positive")
        references = tuple(references)
        for offset in range(0, len(references), batch_size):
            batch = references[offset : offset + batch_size]
            scopes = {}
            for ref in batch:
                for part in ref.parts:
                    for source in (*part.history, part):
                        key = (source.dataset_revision_id, source.revision_fingerprint)
                        scopes.setdefault(key, set()).add(str(part.listing_sid))
            loaded = {}
            for (revision, fingerprint), listing_ids in scopes.items():
                frame = self.reader.read(
                    dataset_revision_id=revision,
                    revision_fingerprint=fingerprint,
                    data_root=self.data_root,
                    request=DatasetReadRequest(subject_keys=tuple(sorted(listing_ids))),
                ).frame
                loaded[(revision, fingerprint)] = (
                    frame,
                    frame.groupby("listing_sid", sort=False).indices,
                )

            def read(_loaded=loaded, **kwargs):
                frame, indices = _loaded[
                    (kwargs["dataset_revision_id"], kwargs["revision_fingerprint"])
                ]
                request = kwargs["request"]
                if len(request.subject_keys) != 1:
                    raise ValueError("batched_history_requires_one_listing")
                index = indices.get(request.subject_keys[0])
                result = frame.iloc[index].copy() if index is not None else frame.iloc[:0].copy()
                if request.start is not None:
                    result = result.loc[result.session_date.dt.date >= request.start]
                if request.end is not None:
                    result = result.loc[result.session_date.dt.date <= request.end]
                return SimpleNamespace(frame=result)

            # The copy is local to this generator: concurrent readers never see
            # an altered service/reader. All normal identity/overlap checks run.
            local = copy(self)
            local.reader = SimpleNamespace(read=read)
            for ref in batch:
                yield ref, read_security_history(local, ref)

    def publish_market(self, listing_sid, revision_id, *, expected_generation):
        """Adopt a verified existing artifact, never a second history/latest table."""
        self._candidate()
        reference = self.reference(listing_sid, "market_daily_bar", revision_id=revision_id)
        frame = self.read(reference)
        with self.engine.begin() as c:
            # Serialize this asset/dimension only, including first publication.
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                dict(key=f"asset:market_daily_bar:{listing_sid}"),
            )
            old = (
                c.execute(
                    text(
                        "SELECT dataset_revision_id,generation FROM data.asset_dimension_head "
                        "WHERE listing_sid=:listing AND dimension_key='market_daily_bar' FOR UPDATE"
                    ),
                    dict(listing=listing_sid),
                )
                .mappings()
                .first()
            )
            generation = old["generation"] if old else 0
            if generation != expected_generation:
                raise ValueError("asset_dimension_generation_conflict")
            if not c.scalar(
                text(
                    "SELECT EXISTS(SELECT 1 FROM data.dataset_quality_assessment "
                    "WHERE dataset_revision_id=:id AND admission_status='passed' "
                    "AND blocker_count=0)"
                ),
                dict(id=revision_id),
            ):
                raise ValueError("asset_dimension_quality_not_passed")
            if old:
                if old["dataset_revision_id"] == revision_id:
                    return reference
                prior = self.read(
                    self.reference(
                        listing_sid, "market_daily_bar", revision_id=old["dataset_revision_id"]
                    )
                )
                if (
                    frame.session_date.min() > prior.session_date.min()
                    or frame.session_date.max() < prior.session_date.max()
                ):
                    from style_rotation.data.reviewed_lifecycle import verified_terminal_trim
                    if not verified_terminal_trim(c, reference, prior, frame):
                        raise ValueError("asset_history_cannot_be_truncated")
            c.execute(
                text(
                    "INSERT INTO data.asset_dimension_head "
                    "(listing_sid,dimension_key,dataset_revision_id,generation) "
                    "VALUES(:listing,'market_daily_bar',:revision,:generation) "
                    "ON CONFLICT(listing_sid,dimension_key) DO UPDATE SET "
                    "dataset_revision_id=excluded.dataset_revision_id, "
                    "generation=excluded.generation,updated_at=now()"
                ),
                dict(listing=listing_sid, revision=revision_id, generation=generation + 1),
            )
        return reference

    def status_references(self, security_sids):
        from style_rotation.data.asset_status import AssetStatusRepository

        return AssetStatusRepository(self.engine).references(security_sids)

    def status_reference(self, security_sid, *, revision_id=None):
        from style_rotation.data.asset_status import AssetStatusRepository

        return AssetStatusRepository(self.engine).reference(security_sid, revision_id=revision_id)

    def universe_id(self, universe_key):
        """Resolve an explicitly named logical pool, without changing published heads."""
        self._candidate()
        with self.engine.connect() as c:
            rows = (
                c.execute(
                    text(
                        "SELECT universe_definition_id FROM catalog.universe_definition "
                        "WHERE universe_key=:key"
                    ),
                    dict(key=universe_key),
                )
                .scalars()
                .all()
            )
        if len(rows) != 1:
            raise ValueError("unified_universe_identity_missing_or_ambiguous")
        return rows[0]

    def membership_reference(self, universe_id, *, revision_id=None):
        from style_rotation.data.membership_history import pin_membership

        reference = pin_membership(self.engine, universe_id, revision_id=revision_id)
        if revision_id is None:
            from dataclasses import replace

            from style_rotation.data.ingestion.membership_head import verified_member_through

            verified = verified_member_through(self.engine, reference)
            if verified < reference.coverage_end:
                reference = replace(reference, coverage_end=verified)
        return reference

    def membership(self, universe_id, *, as_of, revision_id=None):
        """A one-day projection of the same frozen historical membership input."""
        reference = self.membership_reference(universe_id, revision_id=revision_id)
        return dict(
            membership_revision_id=str(reference.membership_revision_id),
            content_fingerprint=reference.content_fingerprint,
            as_of=as_of,
            knowledge_cutoff_at=reference.knowledge_cutoff_at,
            security_sids=tuple(str(sid) for sid in reference.members(as_of)),
            identity_evidence_fingerprint=sha256_hexdigest(reference.identities),
            membership_reference_fingerprint=reference.fingerprint,
            historical_pit_claimed=False,
        )

    def reconcile_membership(self, left_revision, right_revision, *, start, end):
        self._candidate()
        if left_revision == right_revision:
            raise ValueError("membership_self_comparison_is_not_reconciliation")
        with self.engine.begin() as c:
            groups = []
            cutoffs = []
            for revision in (left_revision, right_revision):
                coverage = (
                    c.execute(
                        text(
                            "SELECT coverage_start,coverage_end,knowledge_cutoff_at FROM data."
                            "membership_revision "
                            "WHERE membership_revision_id=:id"
                        ),
                        dict(id=revision),
                    )
                    .mappings()
                    .one()
                )
                if coverage["coverage_start"] > start or coverage["coverage_end"] < end:
                    raise ValueError("membership_comparison_outside_evidence_window")
                cutoffs.append(coverage["knowledge_cutoff_at"])
                groups.append(
                    list(
                        c.execute(
                            text(
                                "SELECT security_sid,effective_from,effective_to "
                                "FROM data.universe_membership_interval "
                                "WHERE membership_revision_id=:id"
                            ),
                            dict(id=revision),
                        ).mappings()
                    )
                )
            cutoff = max(cutoffs)
            links = list(
                c.execute(
                    text(
                        "SELECT * FROM catalog.security_identity_resolution WHERE known_at<=:known "
                        "ORDER BY alias_security_sid,effective_from"
                    ),
                    dict(known=cutoff),
                ).mappings()
            )
            differences = compare_membership(
                *groups, start, end, identity_links=links, known_at=cutoff
            )
            evidence = dict(
                differences=differences,
                scope="effective_membership_only",
                identity_knowledge_cutoff=str(cutoff),
                identity_evidence_fingerprint=sha256_hexdigest([dict(r) for r in links]),
                full_history_certified=False,
            )
            identity = dict(
                left=str(left_revision), right=str(right_revision), start=str(start), end=str(end)
            )
            rid = uuid5(NAMESPACE_URL, "membership-reconciliation:" + sha256_hexdigest(identity))
            c.execute(
                text(
                    "INSERT INTO data.membership_reconciliation "
                    "(reconciliation_id,left_revision_id,right_revision_id,coverage_start,"
                    "coverage_end,result,evidence) VALUES(:id,:left,:right,:start,:end,:result,"
                    "CAST(:evidence AS jsonb)) ON CONFLICT DO NOTHING"
                ),
                dict(
                    id=rid,
                    left=left_revision,
                    right=right_revision,
                    start=start,
                    end=end,
                    result="conflict" if differences else "matched",
                    evidence=json.dumps(evidence),
                ),
            )
            stored = (
                c.execute(
                    text(
                        "SELECT reconciliation_id,result,evidence FROM data.membership_rec"
                        "onciliation "
                        "WHERE left_revision_id=:left AND right_revision_id=:right "
                        "AND coverage_start=:start AND coverage_end=:end"
                    ),
                    dict(left=left_revision, right=right_revision, start=start, end=end),
                )
                .mappings()
                .one()
            )
            if (
                stored["result"] != ("conflict" if differences else "matched")
                or stored["evidence"]["differences"] != differences
            ):
                raise ValueError("immutable_membership_reconciliation_changed")
            rid = stored["reconciliation_id"]
        return dict(
            reconciliation_id=str(rid),
            **identity,
            **evidence,
            result="conflict" if differences else "matched",
        )
