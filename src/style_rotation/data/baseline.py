"""v0.24 evidence and revision publication against the clean database baseline."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Engine, and_, insert, select, update

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.revision.contracts import DatasetRevisionManifest
from style_rotation.persistence.publication_lock import transaction_lock
from style_rotation.persistence.v024_schema import V024_METADATA

InputKind = Literal[
    "source_snapshot",
    "qualified_import_snapshot",
    "dataset_revision",
]
UsageProfile = Literal["research_backtest", "production_current"]

_ARTIFACT = V024_METADATA.tables["lineage.artifact"]
_IMPORT = V024_METADATA.tables["data.qualified_import_snapshot"]
_SOURCE = V024_METADATA.tables["data.source_snapshot"]
_DEFINITION = V024_METADATA.tables["data.dataset_definition"]
_CONTRACT_ATTESTATION = V024_METADATA.tables["data.dataset_contract_attestation"]
_REVISION = V024_METADATA.tables["data.dataset_revision"]
_PARTITION = V024_METADATA.tables["data.dataset_revision_partition"]
_INPUT = V024_METADATA.tables["data.dataset_revision_input"]
_QUALITY = V024_METADATA.tables["data.dataset_quality_assessment"]
_DEPENDENCY = V024_METADATA.tables["lineage.artifact_dependency"]
_UNIVERSE = V024_METADATA.tables["catalog.universe_definition"]
_MEMBERSHIP_REVISION = V024_METADATA.tables["data.membership_revision"]
_MEMBERSHIP = V024_METADATA.tables["data.universe_membership_interval"]
_BINDING = V024_METADATA.tables["data.asset_pool_data_binding"]
_RELEASE = V024_METADATA.tables["data.asset_pool_release"]
_GATE = V024_METADATA.tables["data.quality_gate_assessment"]
_RESEARCH_ASSET_STATE = V024_METADATA.tables["data.research_asset_state_interval"]
_PRODUCTION_ELIGIBILITY = V024_METADATA.tables["data.production_eligibility_snapshot"]
_HEAD = V024_METADATA.tables["data.asset_pool_head"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QualifiedImportManifest(StrictModel):
    """A reviewed export, explicitly weaker than exact provider Raw evidence."""

    schema_version: Literal["v0.24.qualified_import_manifest.v1"] = (
        "v0.24.qualified_import_manifest.v1"
    )
    source_system_key: str = Field(min_length=1)
    source_release_key: str = Field(min_length=1)
    source_schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    extraction_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    extracted_at: datetime
    knowledge_cutoff_at: datetime
    media_type: str = Field(min_length=1)
    byte_count: int = Field(gt=0)
    row_count: int = Field(gt=0)
    object_uri: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    reconciliation_document: dict[str, Any]
    approval_document: dict[str, Any]

    @model_validator(mode="after")
    def validate_disclosures(self) -> QualifiedImportManifest:
        if self.extracted_at.tzinfo is None or self.knowledge_cutoff_at.tzinfo is None:
            raise ValueError("Qualified-import timestamps must be timezone-aware")
        required_approval = {
            "review_status",
            "reviewed_by",
            "provider_raw_claim",
            "provider_pit_claim",
            "known_limitations",
        }
        if not required_approval <= set(self.approval_document):
            raise ValueError("Qualified import omits required approval disclosures")
        if self.approval_document["review_status"] != "approved":
            raise ValueError("Only an approved reviewed export may enter the baseline")
        if self.approval_document["provider_raw_claim"] is not False:
            raise ValueError("Qualified import cannot claim exact provider Raw")
        if self.approval_document["provider_pit_claim"] is not False:
            raise ValueError("Qualified import cannot claim provider-native PIT")
        return self

    @property
    def semantic_fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="python"))


@dataclass(frozen=True, slots=True)
class RevisionInput:
    input_kind: InputKind
    input_id: uuid.UUID
    input_fingerprint: str
    role: str
    ordinal: int


@dataclass(frozen=True, slots=True)
class DatasetAssessment:
    quality_assessment_id: uuid.UUID
    dataset_revision_id: uuid.UUID
    usage_profile: UsageProfile
    policy_key: str
    policy_fingerprint: str
    admission_status: Literal["passed", "blocked"]
    blocker_count: int
    finding_document: dict[str, Any]
    disclosure_document: dict[str, Any]
    assessed_at: datetime

    @property
    def assessment_fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "dataset_revision_id": self.dataset_revision_id,
                "usage_profile": self.usage_profile,
                "policy_key": self.policy_key,
                "policy_fingerprint": self.policy_fingerprint,
                "admission_status": self.admission_status,
                "blocker_count": self.blocker_count,
                "findings": self.finding_document,
                "disclosure": self.disclosure_document,
            }
        )


@dataclass(frozen=True, slots=True)
class ResearchAssetBinding:
    dataset_role: str
    data_category: str
    dataset_key: str
    dataset_revision_id: uuid.UUID
    quality_assessment_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class ResearchAssetStateRow:
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    effective_from: date
    effective_to: date
    reason_codes: tuple[str, ...] = ()
    is_member: bool = True
    has_usable_market_data: bool = True
    is_tradable: bool = True
    valuation_state: str = "system_total_return_close_available"


@dataclass(frozen=True, slots=True)
class FixedMembershipRow:
    security_sid: uuid.UUID
    effective_from: date
    effective_to: date | None
    source_fingerprint: str


@dataclass(frozen=True, slots=True)
class MembershipPublication:
    universe_definition_id: uuid.UUID
    membership_revision_id: uuid.UUID
    content_fingerprint: str
    membership_count: int
    reused: bool


@dataclass(frozen=True, slots=True)
class ResearchAssetPoolPublication:
    asset_pool_revision_id: uuid.UUID
    quality_gate_id: uuid.UUID
    data_binding_set_id: uuid.UUID
    release_fingerprint: str
    asset_state_count: int
    reused: bool


@dataclass(frozen=True, slots=True)
class ProductionEligibilityRow:
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    is_current_member: bool
    is_quotable: bool
    is_tradable: bool
    freshness_state: Literal["fresh", "stale_within_policy", "blocked"]
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProductionAssetPoolPublication:
    asset_pool_revision_id: uuid.UUID
    quality_gate_id: uuid.UUID
    data_binding_set_id: uuid.UUID
    release_fingerprint: str
    eligibility_count: int
    reused: bool


class V024BaselineRepository:
    """Transactional writer for the one v0.24 metadata and activation lane."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def register_dataset_definitions(
        self,
        catalog: DataContractsCatalog,
        *,
        contract_release_sha256: str,
        data_contract_sha256: str,
        partition_bucket_count: int = 32,
    ) -> tuple[str, ...]:
        if partition_bucket_count < 1:
            raise ValueError("partition bucket count must be positive")
        _require_sha256(contract_release_sha256, label="contract release")
        _require_sha256(data_contract_sha256, label="Data Contract component")
        rows: list[dict[str, Any]] = []
        contract_fingerprints: dict[str, str] = {}
        for dataset in catalog.datasets:
            contract_fingerprints[dataset.key] = sha256_hexdigest(dataset.model_dump(mode="json"))
            document = {
                "dataset_key": dataset.key,
                "data_category": dataset.data_category,
                "subject_identity": dataset.subject_identity,
                "time_axis": dataset.time_axis,
                "availability_axis": dataset.availability_axis,
                "partition_bucket_count": partition_bucket_count,
                "contract_release_sha256": contract_release_sha256,
            }
            rows.append({**document, "definition_fingerprint": sha256_hexdigest(document)})
        with self._engine.begin() as connection:
            for row in rows:
                existing_row = (
                    connection.execute(
                        select(_DEFINITION).where(_DEFINITION.c.dataset_key == row["dataset_key"])
                    )
                    .mappings()
                    .one_or_none()
                )
                if existing_row is None:
                    connection.execute(insert(_DEFINITION).values(**row))
                    existing: dict[str, Any] = dict(row)
                else:
                    existing = dict(existing_row)
                if existing_row is not None and any(
                    existing[key] != value
                    for key, value in row.items()
                    if key not in {"contract_release_sha256", "definition_fingerprint"}
                ):
                    raise ValueError(f"v0.24 dataset definition drift: {row['dataset_key']}")
                attestation_document = {
                    "dataset_key": row["dataset_key"],
                    "data_contract_sha256": data_contract_sha256,
                    "contract_dataset_fingerprint": contract_fingerprints[row["dataset_key"]],
                    "dataset_definition_fingerprint": existing["definition_fingerprint"],
                }
                attestation = {
                    **attestation_document,
                    "conformance_fingerprint": sha256_hexdigest(attestation_document),
                    "attested_at": datetime.now(UTC),
                }
                recorded = (
                    connection.execute(
                        select(_CONTRACT_ATTESTATION).where(
                            and_(
                                _CONTRACT_ATTESTATION.c.dataset_key == row["dataset_key"],
                                _CONTRACT_ATTESTATION.c.data_contract_sha256
                                == data_contract_sha256,
                            )
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                if recorded is None:
                    connection.execute(insert(_CONTRACT_ATTESTATION).values(**attestation))
                elif (
                    any(recorded[key] != value for key, value in attestation_document.items())
                    or recorded["conformance_fingerprint"] != attestation["conformance_fingerprint"]
                ):
                    raise ValueError(
                        f"v0.24 Dataset contract attestation drift: {row['dataset_key']}"
                    )
        return tuple(row["dataset_key"] for row in rows)

    def record_qualified_import(
        self,
        manifest: QualifiedImportManifest,
        *,
        payload_path: Path,
    ) -> uuid.UUID:
        _verify_file(payload_path, manifest.content_hash, manifest.byte_count)
        import_snapshot_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:qualified-import:{manifest.semantic_fingerprint}",
        )
        artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:artifact:qualified-import:{manifest.semantic_fingerprint}",
        )
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            natural_existing = (
                connection.execute(
                    select(_IMPORT).where(
                        and_(
                            _IMPORT.c.source_system_key == manifest.source_system_key,
                            _IMPORT.c.source_release_key == manifest.source_release_key,
                            _IMPORT.c.content_hash == manifest.content_hash,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            if natural_existing is not None:
                stable_fields = {
                    "source_schema_fingerprint",
                    "media_type",
                    "byte_count",
                    "row_count",
                    "object_uri",
                    "reconciliation_document",
                    "approval_document",
                }
                candidate = manifest.model_dump(mode="python")
                if any(natural_existing[field] != candidate[field] for field in stable_fields):
                    raise ValueError("v0.24 qualified-import natural identity has semantic drift")
                return uuid.UUID(str(natural_existing["import_snapshot_id"]))
            existing = connection.scalar(
                select(_IMPORT.c.import_snapshot_id).where(
                    _IMPORT.c.import_snapshot_id == import_snapshot_id
                )
            )
            if existing is not None:
                return import_snapshot_id
            connection.execute(
                insert(_ARTIFACT).values(
                    artifact_id=artifact_id,
                    artifact_type="qualified_import_snapshot",
                    artifact_key=(f"{manifest.source_system_key}:{manifest.source_release_key}"),
                    semantic_fingerprint=manifest.semantic_fingerprint,
                    content_hash=manifest.content_hash,
                    storage_uri=manifest.object_uri,
                    metadata_document={"schema_version": manifest.schema_version},
                    published_at=now,
                )
            )
            connection.execute(
                insert(_IMPORT).values(
                    import_snapshot_id=import_snapshot_id,
                    artifact_id=artifact_id,
                    **manifest.model_dump(
                        mode="python",
                        exclude={"schema_version"},
                    ),
                )
            )
        return import_snapshot_id

    def publish_dataset_revision(
        self,
        manifest: DatasetRevisionManifest,
        *,
        knowledge_cutoff_at: datetime,
        inputs: tuple[RevisionInput, ...],
    ) -> uuid.UUID:
        if knowledge_cutoff_at.tzinfo is None:
            raise ValueError("Dataset knowledge cutoff must be timezone-aware")
        if not inputs:
            raise ValueError("A dataset revision requires explicit input lineage")
        revision_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:dataset-revision:{manifest.revision_fingerprint}",
        )
        artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:artifact:dataset-revision:{manifest.revision_fingerprint}",
        )
        parent_id: uuid.UUID | None = None
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            transaction_lock(connection, "dataset-revision:" + str(revision_id))
            existing = (
                connection.execute(
                    select(_REVISION).where(_REVISION.c.dataset_revision_id == revision_id)
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                expected = dict(
                    dataset_key=manifest.dataset_key,
                    revision_fingerprint=manifest.revision_fingerprint,
                    schema_fingerprint=manifest.schema_fingerprint,
                    cleaning_fingerprint=manifest.cleaning_version_fingerprint,
                    generation_fingerprint=manifest.generation_fingerprint,
                    coverage_start=manifest.coverage_start,
                    coverage_end=manifest.coverage_end,
                    row_count=manifest.row_count,
                    partition_count=len(manifest.partitions),
                )
                if any(existing[k] != v for k, v in expected.items()):
                    raise ValueError("dataset_revision_identity_collision")
                observed = (
                    connection.execute(
                        select(_INPUT).where(_INPUT.c.dataset_revision_id == revision_id)
                    )
                    .mappings()
                    .all()
                )
                fields = ("input_kind", "input_id", "input_fingerprint", "role", "ordinal")

                def normalize(rows):
                    return sorted(tuple(str(row[k]) for k in fields) for row in rows)

                if normalize(observed) != normalize([asdict(i) for i in inputs]):
                    raise ValueError("dataset_revision_lineage_collision")
                observed_parts = (
                    connection.execute(
                        select(_PARTITION).where(_PARTITION.c.dataset_revision_id == revision_id)
                    )
                    .mappings()
                    .all()
                )
                expected_parts = {
                    p.partition_key: (
                        p.payload_hash,
                        p.relative_object_path,
                        p.byte_count,
                        p.row_count,
                        p.coverage_start,
                        p.coverage_end,
                    )
                    for p in manifest.partitions
                }
                actual_parts = {
                    p["partition_key"]: (
                        p["payload_hash"],
                        p["object_uri"],
                        p["byte_count"],
                        p["row_count"],
                        p["coverage_start"],
                        p["coverage_end"],
                    )
                    for p in observed_parts
                }
                scopes = {
                    p.partition_key: json.dumps(
                        dict(
                            subject_keys=p.subject_keys,
                            source_fingerprints_by_subject=p.source_fingerprints_by_subject,
                        ),
                        sort_keys=True,
                        default=str,
                    )
                    for p in manifest.partitions
                }
                actual_scopes = {
                    p["partition_key"]: json.dumps(p["subject_scope"], sort_keys=True, default=str)
                    for p in observed_parts
                }
                if expected_parts != actual_parts or scopes != actual_scopes:
                    raise ValueError("dataset_revision_partition_collision")
                artifact = (
                    connection.execute(
                        select(_ARTIFACT).where(_ARTIFACT.c.artifact_id == artifact_id)
                    )
                    .mappings()
                    .one_or_none()
                )
                if (
                    artifact is None
                    or artifact["semantic_fingerprint"] != manifest.revision_fingerprint
                ):
                    raise ValueError("dataset_revision_artifact_incomplete")
                parent_fp = (
                    connection.scalar(
                        select(_REVISION.c.revision_fingerprint).where(
                            _REVISION.c.dataset_revision_id == existing["parent_revision_id"]
                        )
                    )
                    if existing["parent_revision_id"]
                    else None
                )
                if parent_fp != manifest.parent_revision_fingerprint:
                    raise ValueError("dataset_revision_parent_collision")
                return revision_id
            definition = (
                connection.execute(
                    select(_DEFINITION).where(_DEFINITION.c.dataset_key == manifest.dataset_key)
                )
                .mappings()
                .one_or_none()
            )
            if definition is None:
                raise ValueError(f"Unknown v0.24 Dataset: {manifest.dataset_key}")
            if (
                definition["subject_identity"] != manifest.subject_identity
                or definition["time_axis"] != manifest.time_axis
                or definition["availability_axis"] != manifest.availability_axis
            ):
                raise ValueError("Dataset revision axes differ from its registered contract")
            if manifest.parent_revision_fingerprint is not None:
                parent_id = connection.scalar(
                    select(_REVISION.c.dataset_revision_id).where(
                        and_(
                            _REVISION.c.dataset_key == manifest.dataset_key,
                            _REVISION.c.revision_fingerprint
                            == manifest.parent_revision_fingerprint,
                        )
                    )
                )
                if parent_id is None:
                    raise ValueError("Dataset parent revision is not published")
            _validate_inputs(connection, inputs)
            connection.execute(
                insert(_ARTIFACT).values(
                    artifact_id=artifact_id,
                    artifact_type="dataset_revision",
                    artifact_key=f"{manifest.dataset_key}:{manifest.revision_fingerprint}",
                    semantic_fingerprint=manifest.revision_fingerprint,
                    content_hash=manifest.revision_fingerprint,
                    storage_uri=None,
                    metadata_document={"schema_version": manifest.schema_version},
                    published_at=now,
                )
            )
            connection.execute(
                insert(_REVISION).values(
                    dataset_revision_id=revision_id,
                    dataset_key=manifest.dataset_key,
                    artifact_id=artifact_id,
                    parent_revision_id=parent_id,
                    revision_fingerprint=manifest.revision_fingerprint,
                    schema_fingerprint=manifest.schema_fingerprint,
                    cleaning_fingerprint=manifest.cleaning_version_fingerprint,
                    generation_fingerprint=manifest.generation_fingerprint,
                    knowledge_cutoff_at=knowledge_cutoff_at,
                    coverage_start=manifest.coverage_start,
                    coverage_end=manifest.coverage_end,
                    row_count=manifest.row_count,
                    partition_count=len(manifest.partitions),
                    published_at=now,
                )
            )
            connection.execute(
                insert(_PARTITION),
                [
                    {
                        "dataset_revision_id": revision_id,
                        "partition_key": item.partition_key,
                        "payload_hash": item.payload_hash,
                        "object_uri": item.relative_object_path,
                        "byte_count": item.byte_count,
                        "row_count": item.row_count,
                        "coverage_start": item.coverage_start,
                        "coverage_end": item.coverage_end,
                        "subject_scope": {
                            "subject_keys": item.subject_keys,
                            "source_fingerprints_by_subject": (item.source_fingerprints_by_subject),
                        },
                    }
                    for item in manifest.partitions
                ],
            )
            connection.execute(
                insert(_INPUT),
                [
                    {
                        "dataset_revision_id": revision_id,
                        "input_kind": item.input_kind,
                        "input_id": item.input_id,
                        "input_fingerprint": item.input_fingerprint,
                        "role": item.role,
                        "ordinal": item.ordinal,
                    }
                    for item in inputs
                ],
            )
        return revision_id

    def record_dataset_assessment(self, assessment: DatasetAssessment) -> uuid.UUID:
        if assessment.assessed_at.tzinfo is None:
            raise ValueError("Assessment timestamp must be timezone-aware")
        if (assessment.admission_status == "passed") != (assessment.blocker_count == 0):
            raise ValueError("Assessment status and blocker count disagree")
        with self._engine.begin() as connection:
            transaction_lock(connection, "dataset-quality:" + str(assessment.quality_assessment_id))
            existing = (
                connection.execute(
                    select(_QUALITY).where(
                        _QUALITY.c.quality_assessment_id == assessment.quality_assessment_id
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                for key in (
                    "dataset_revision_id",
                    "usage_profile",
                    "policy_key",
                    "assessment_fingerprint",
                    "admission_status",
                    "blocker_count",
                ):
                    if existing[key] != getattr(assessment, key):
                        raise ValueError("dataset_quality_identity_collision")
                return assessment.quality_assessment_id
            connection.execute(
                insert(_QUALITY).values(
                    **asdict(assessment),
                    assessment_fingerprint=assessment.assessment_fingerprint,
                )
            )
        return assessment.quality_assessment_id

    def publish_fixed_membership(
        self,
        *,
        universe_key: str,
        methodology_document: dict[str, Any],
        members: tuple[FixedMembershipRow, ...],
        knowledge_cutoff_at: datetime,
        coverage_end: date,
        qualified_import_snapshot_id: uuid.UUID,
    ) -> MembershipPublication:
        """Publish a reviewed fixed research universe with time-local starts.

        This fixed source universe describes candidates available to an
        experiment, not the experiment's chosen holdings. The experiment may
        resolve the full pool dynamically or select a strict subset. Each
        Security enters the source universe on its own first supported session
        and remains unavailable before that date.
        """

        if knowledge_cutoff_at.tzinfo is None:
            raise ValueError("Membership knowledge cutoff must be timezone-aware")
        if not universe_key or not members:
            raise ValueError("Fixed membership requires a universe key and members")
        ordered_members = tuple(
            sorted(members, key=lambda item: (str(item.security_sid), item.effective_from))
        )
        if len({item.security_sid for item in ordered_members}) != len(ordered_members):
            raise ValueError("Fixed membership requires one interval per Security")
        if any(
            item.effective_to is not None and item.effective_to <= item.effective_from
            for item in ordered_members
        ):
            raise ValueError("Fixed membership contains an empty or reversed interval")
        coverage_start = min(item.effective_from for item in ordered_members)
        if coverage_end < coverage_start:
            raise ValueError("Fixed membership coverage is reversed")
        methodology_fingerprint = sha256_hexdigest(methodology_document)
        universe_definition_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:universe:{universe_key}:{methodology_fingerprint}",
        )
        content_fingerprint = sha256_hexdigest(
            {
                "universe_definition_id": universe_definition_id,
                "members": [asdict(item) for item in ordered_members],
                "knowledge_cutoff_at": knowledge_cutoff_at,
                "coverage_end": coverage_end,
                "qualified_import_snapshot_id": qualified_import_snapshot_id,
            }
        )
        membership_revision_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:membership-revision:{content_fingerprint}",
        )
        artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:artifact:membership-revision:{content_fingerprint}",
        )
        dependency_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:dependency:{artifact_id}:{qualified_import_snapshot_id}",
        )
        published_at = datetime.now(UTC)
        with self._engine.begin() as connection:
            import_artifact_id = connection.scalar(
                select(_IMPORT.c.artifact_id).where(
                    _IMPORT.c.import_snapshot_id == qualified_import_snapshot_id
                )
            )
            if import_artifact_id is None:
                raise LookupError("Fixed membership qualified import is not registered")
            existing = connection.scalar(
                select(_MEMBERSHIP_REVISION.c.membership_revision_id).where(
                    _MEMBERSHIP_REVISION.c.membership_revision_id == membership_revision_id
                )
            )
            if existing is not None:
                return MembershipPublication(
                    universe_definition_id=universe_definition_id,
                    membership_revision_id=membership_revision_id,
                    content_fingerprint=content_fingerprint,
                    membership_count=len(ordered_members),
                    reused=True,
                )
            existing_universe = connection.scalar(
                select(_UNIVERSE.c.universe_definition_id).where(
                    _UNIVERSE.c.universe_definition_id == universe_definition_id
                )
            )
            if existing_universe is None:
                connection.execute(
                    insert(_UNIVERSE).values(
                        universe_definition_id=universe_definition_id,
                        universe_key=universe_key,
                        membership_mode="fixed_research_selection",
                        methodology_document=methodology_document,
                        methodology_fingerprint=methodology_fingerprint,
                    )
                )
            connection.execute(
                insert(_ARTIFACT).values(
                    artifact_id=artifact_id,
                    artifact_type="membership_revision",
                    artifact_key=f"{universe_key}:{content_fingerprint}",
                    semantic_fingerprint=content_fingerprint,
                    content_hash=content_fingerprint,
                    storage_uri=None,
                    metadata_document={
                        "qualified_import_snapshot_id": str(qualified_import_snapshot_id),
                        "membership_mode": "fixed_research_selection",
                    },
                    published_at=published_at,
                )
            )
            connection.execute(
                insert(_DEPENDENCY).values(
                    artifact_dependency_id=dependency_id,
                    artifact_id=artifact_id,
                    depends_on_artifact_id=import_artifact_id,
                    role="qualified_import",
                    ordinal=0,
                )
            )
            connection.execute(
                insert(_MEMBERSHIP_REVISION).values(
                    membership_revision_id=membership_revision_id,
                    universe_definition_id=universe_definition_id,
                    artifact_id=artifact_id,
                    knowledge_cutoff_at=knowledge_cutoff_at,
                    coverage_start=coverage_start,
                    coverage_end=coverage_end,
                    content_fingerprint=content_fingerprint,
                    disclosure_document={
                        "membership_mode": "fixed_research_selection",
                        "membership_start": "first_supported_market_session_per_security",
                        "provider_pit_claim": False,
                        "full_lifetime_history_required": False,
                    },
                )
            )
            connection.execute(
                insert(_MEMBERSHIP),
                [
                    {
                        "membership_revision_id": membership_revision_id,
                        "universe_definition_id": universe_definition_id,
                        "security_sid": item.security_sid,
                        "effective_from": item.effective_from,
                        "effective_to": item.effective_to,
                        "known_at": knowledge_cutoff_at,
                        "knowledge_class": "fixed_research_selection_reviewed",
                        "source_fingerprint": item.source_fingerprint,
                    }
                    for item in ordered_members
                ],
            )
        return MembershipPublication(
            universe_definition_id=universe_definition_id,
            membership_revision_id=membership_revision_id,
            content_fingerprint=content_fingerprint,
            membership_count=len(ordered_members),
            reused=False,
        )

    def publish_research_asset_pool(
        self,
        *,
        universe_definition_id: uuid.UUID,
        membership_revision_id: uuid.UUID,
        bindings: tuple[ResearchAssetBinding, ...],
        asset_states: tuple[ResearchAssetStateRow, ...],
        knowledge_cutoff_at: datetime,
        coverage_start: date,
        coverage_end: date,
        disclosure_document: dict[str, Any],
        activation_channel: str = "research_default",
        quality_policy_key: str = "research_asset_state_quality_v0.24",
    ) -> ResearchAssetPoolPublication:
        """Publish one passed research release from exact qualified inputs.

        Asset state is objective input evidence, not experiment readiness.
        Intervals describe time-local membership, usable market data, trading,
        and valuation state. Factor/model warm-up and experiment selection are
        resolved only after the exact research configuration is known.
        """

        if knowledge_cutoff_at.tzinfo is None:
            raise ValueError("Asset Pool knowledge cutoff must be timezone-aware")
        if coverage_end < coverage_start:
            raise ValueError("Asset Pool coverage is reversed")
        if not bindings or not asset_states:
            raise ValueError("Research Asset Pool requires bindings and asset-state intervals")
        ordered_bindings = tuple(sorted(bindings, key=lambda item: item.dataset_role))
        if len({item.dataset_role for item in ordered_bindings}) != len(ordered_bindings):
            raise ValueError("Research Asset Pool binding roles must be unique")
        ordered_asset_states = tuple(
            sorted(
                asset_states,
                key=lambda item: (
                    str(item.security_sid),
                    item.effective_from,
                    item.effective_to,
                ),
            )
        )
        if any(item.effective_to <= item.effective_from for item in ordered_asset_states):
            raise ValueError("Research asset-state interval is empty or reversed")
        nonmember_prices = [
            item
            for item in ordered_asset_states
            if item.has_usable_market_data and not item.is_member
        ]
        if nonmember_prices and (
            self._engine.url.database != "style_rotation_v030_candidate"
            or any(
                "historical_member_exit_holding_only" not in item.reason_codes
                for item in nonmember_prices
            )
        ):
            raise ValueError("Nonmember prices require candidate holding-only evidence")
        release_document = {
            "usage_profile": "research_backtest",
            "activation_channel": activation_channel,
            "universe_definition_id": universe_definition_id,
            "membership_revision_id": membership_revision_id,
            "bindings": [asdict(item) for item in ordered_bindings],
            "asset_states": [asdict(item) for item in ordered_asset_states],
            "knowledge_cutoff_at": knowledge_cutoff_at,
            "coverage_start": coverage_start,
            "coverage_end": coverage_end,
            "disclosure": disclosure_document,
        }
        release_fingerprint = sha256_hexdigest(release_document)
        asset_pool_revision_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:research-asset-pool:{release_fingerprint}",
        )
        data_binding_set_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:data-binding-set:{release_fingerprint}",
        )
        gate_document = {
            "asset_pool_revision_id": asset_pool_revision_id,
            "usage_profile": "research_backtest",
            "policy_key": quality_policy_key,
            "admission_status": "passed",
            "blocker_count": 0,
            "release_fingerprint": release_fingerprint,
            "disclosure": disclosure_document,
        }
        gate_fingerprint = sha256_hexdigest(gate_document)
        quality_gate_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:research-quality-gate:{gate_fingerprint}",
        )
        assessed_at = datetime.now(UTC)
        with self._engine.begin() as connection:
            existing = connection.scalar(
                select(_RELEASE.c.asset_pool_revision_id).where(
                    _RELEASE.c.asset_pool_revision_id == asset_pool_revision_id
                )
            )
            if existing is not None:
                return ResearchAssetPoolPublication(
                    asset_pool_revision_id=asset_pool_revision_id,
                    quality_gate_id=quality_gate_id,
                    data_binding_set_id=data_binding_set_id,
                    release_fingerprint=release_fingerprint,
                    asset_state_count=len(ordered_asset_states),
                    reused=True,
                )
            connection.execute(
                insert(_BINDING),
                [
                    {
                        "data_binding_set_id": data_binding_set_id,
                        **asdict(item),
                        "usage_profile": "research_backtest",
                        "requirement_level": "required",
                    }
                    for item in ordered_bindings
                ],
            )
            connection.execute(
                insert(_RELEASE).values(
                    asset_pool_revision_id=asset_pool_revision_id,
                    usage_profile="research_backtest",
                    activation_channel=activation_channel,
                    universe_definition_id=universe_definition_id,
                    membership_revision_id=membership_revision_id,
                    data_binding_set_id=data_binding_set_id,
                    profile_state_revision_id=asset_pool_revision_id,
                    quality_gate_id=quality_gate_id,
                    knowledge_cutoff_at=knowledge_cutoff_at,
                    coverage_start=coverage_start,
                    coverage_end=coverage_end,
                    release_fingerprint=release_fingerprint,
                )
            )
            connection.execute(
                insert(_GATE).values(
                    quality_gate_id=quality_gate_id,
                    asset_pool_revision_id=asset_pool_revision_id,
                    usage_profile="research_backtest",
                    policy_key=quality_policy_key,
                    assessed_at=assessed_at,
                    admission_status="passed",
                    blocker_count=0,
                    disclosure_document=disclosure_document,
                    assessment_fingerprint=gate_fingerprint,
                )
            )
            connection.execute(
                insert(_RESEARCH_ASSET_STATE),
                [
                    {
                        "asset_pool_revision_id": asset_pool_revision_id,
                        "quality_gate_id": quality_gate_id,
                        "security_sid": item.security_sid,
                        "listing_sid": item.listing_sid,
                        "effective_from": item.effective_from,
                        "effective_to": item.effective_to,
                        "is_member": item.is_member,
                        "has_usable_market_data": item.has_usable_market_data,
                        "is_tradable": item.is_tradable,
                        "valuation_state": item.valuation_state,
                        "reason_codes": list(item.reason_codes),
                        "source_data_binding_set_id": data_binding_set_id,
                    }
                    for item in ordered_asset_states
                ],
            )
        return ResearchAssetPoolPublication(
            asset_pool_revision_id=asset_pool_revision_id,
            quality_gate_id=quality_gate_id,
            data_binding_set_id=data_binding_set_id,
            release_fingerprint=release_fingerprint,
            asset_state_count=len(ordered_asset_states),
            reused=False,
        )

    def compare_and_swap_asset_pool_head(
        self,
        *,
        usage_profile: UsageProfile,
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID,
        expected_generation: int | None,
        activated_at: datetime | None = None,
    ) -> int:
        """Activate only a passing same-profile release; never mutate the release."""

        activation_time = activated_at or datetime.now(UTC)
        if activation_time.tzinfo is None:
            raise ValueError("Activation timestamp must be timezone-aware")
        with self._engine.begin() as connection:
            current = (
                connection.execute(
                    select(_HEAD).where(
                        and_(
                            _HEAD.c.usage_profile == usage_profile,
                            _HEAD.c.activation_channel == activation_channel,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            if current is None:
                if expected_generation is not None:
                    raise RuntimeError("v024_asset_head_compare_and_swap_conflict")
                next_generation = 1
                connection.execute(
                    insert(_HEAD).values(
                        usage_profile=usage_profile,
                        activation_channel=activation_channel,
                        asset_pool_revision_id=asset_pool_revision_id,
                        generation=next_generation,
                        activated_at=activation_time,
                    )
                )
                return next_generation
            if expected_generation != current["generation"]:
                raise RuntimeError("v024_asset_head_compare_and_swap_conflict")
            next_generation = int(current["generation"]) + 1
            result = connection.execute(
                update(_HEAD)
                .where(
                    and_(
                        _HEAD.c.usage_profile == usage_profile,
                        _HEAD.c.activation_channel == activation_channel,
                        _HEAD.c.generation == expected_generation,
                    )
                )
                .values(
                    asset_pool_revision_id=asset_pool_revision_id,
                    generation=next_generation,
                    activated_at=activation_time,
                )
            )
            if result.rowcount != 1:
                raise RuntimeError("v024_asset_head_compare_and_swap_conflict")
            return next_generation

    def publish_production_asset_pool(
        self,
        *,
        universe_definition_id: uuid.UUID,
        membership_revision_id: uuid.UUID,
        bindings: tuple[ResearchAssetBinding, ...],
        eligibility: tuple[ProductionEligibilityRow, ...],
        observed_at: datetime,
        knowledge_cutoff_at: datetime,
        coverage_start: date,
        coverage_end: date,
        disclosure_document: dict[str, Any],
        activation_channel: str,
        quality_policy_key: str = "production_current_v0.24",
    ) -> ProductionAssetPoolPublication:
        """Publish a passed, market-and-instrument-specific production release.

        A blocked or partial refresh must never call this method.  Every binding
        is independently guarded by PostgreSQL to require a passed
        ``production_current`` Dataset assessment.
        """

        if observed_at.tzinfo is None or knowledge_cutoff_at.tzinfo is None:
            raise ValueError("Production release timestamps must be timezone-aware")
        if coverage_end < coverage_start or observed_at < knowledge_cutoff_at:
            raise ValueError("Production release coverage or timestamps are inconsistent")
        if not activation_channel.startswith("production_"):
            raise ValueError("Production release requires an explicit production channel")
        if not bindings or not eligibility:
            raise ValueError("Production Asset Pool requires bindings and eligibility")
        ordered_bindings = tuple(sorted(bindings, key=lambda item: item.dataset_role))
        if len({item.dataset_role for item in ordered_bindings}) != len(ordered_bindings):
            raise ValueError("Production Asset Pool binding roles must be unique")
        ordered_eligibility = tuple(sorted(eligibility, key=lambda item: str(item.security_sid)))
        if len({item.security_sid for item in ordered_eligibility}) != len(ordered_eligibility):
            raise ValueError("Production eligibility requires one row per Security")
        invalid = [
            item
            for item in ordered_eligibility
            if (
                not item.is_current_member
                or (
                    item.freshness_state in {"fresh", "stale_within_policy"}
                    and not (item.is_quotable and item.is_tradable and not item.reason_codes)
                )
                or (
                    item.freshness_state == "blocked"
                    and (item.is_quotable or item.is_tradable or not item.reason_codes)
                )
            )
        ]
        if invalid:
            raise ValueError("Production eligibility status and reasons are inconsistent")
        if not any(item.freshness_state != "blocked" for item in ordered_eligibility):
            raise ValueError("Production release requires at least one eligible Security")
        release_document = {
            "usage_profile": "production_current",
            "activation_channel": activation_channel,
            "universe_definition_id": universe_definition_id,
            "membership_revision_id": membership_revision_id,
            "bindings": [asdict(item) for item in ordered_bindings],
            "eligibility": [asdict(item) for item in ordered_eligibility],
            "observed_at": observed_at,
            "knowledge_cutoff_at": knowledge_cutoff_at,
            "coverage_start": coverage_start,
            "coverage_end": coverage_end,
            "disclosure": disclosure_document,
        }
        release_fingerprint = sha256_hexdigest(release_document)
        asset_pool_revision_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:production-asset-pool:{release_fingerprint}",
        )
        data_binding_set_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:data-binding-set:{release_fingerprint}",
        )
        gate_document = {
            "asset_pool_revision_id": asset_pool_revision_id,
            "usage_profile": "production_current",
            "policy_key": quality_policy_key,
            "admission_status": "passed",
            "blocker_count": 0,
            "release_fingerprint": release_fingerprint,
            "disclosure": disclosure_document,
        }
        gate_fingerprint = sha256_hexdigest(gate_document)
        quality_gate_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:production-quality-gate:{gate_fingerprint}",
        )
        assessed_at = datetime.now(UTC)
        with self._engine.begin() as connection:
            existing = connection.scalar(
                select(_RELEASE.c.asset_pool_revision_id).where(
                    _RELEASE.c.asset_pool_revision_id == asset_pool_revision_id
                )
            )
            if existing is not None:
                return ProductionAssetPoolPublication(
                    asset_pool_revision_id=asset_pool_revision_id,
                    quality_gate_id=quality_gate_id,
                    data_binding_set_id=data_binding_set_id,
                    release_fingerprint=release_fingerprint,
                    eligibility_count=len(ordered_eligibility),
                    reused=True,
                )
            connection.execute(
                insert(_BINDING),
                [
                    {
                        "data_binding_set_id": data_binding_set_id,
                        **asdict(item),
                        "usage_profile": "production_current",
                        "requirement_level": "required",
                    }
                    for item in ordered_bindings
                ],
            )
            connection.execute(
                insert(_RELEASE).values(
                    asset_pool_revision_id=asset_pool_revision_id,
                    usage_profile="production_current",
                    activation_channel=activation_channel,
                    universe_definition_id=universe_definition_id,
                    membership_revision_id=membership_revision_id,
                    data_binding_set_id=data_binding_set_id,
                    profile_state_revision_id=asset_pool_revision_id,
                    quality_gate_id=quality_gate_id,
                    knowledge_cutoff_at=knowledge_cutoff_at,
                    coverage_start=coverage_start,
                    coverage_end=coverage_end,
                    release_fingerprint=release_fingerprint,
                )
            )
            connection.execute(
                insert(_GATE).values(
                    quality_gate_id=quality_gate_id,
                    asset_pool_revision_id=asset_pool_revision_id,
                    usage_profile="production_current",
                    policy_key=quality_policy_key,
                    assessed_at=assessed_at,
                    admission_status="passed",
                    blocker_count=0,
                    disclosure_document=disclosure_document,
                    assessment_fingerprint=gate_fingerprint,
                )
            )
            connection.execute(
                insert(_PRODUCTION_ELIGIBILITY),
                [
                    {
                        "asset_pool_revision_id": asset_pool_revision_id,
                        "quality_gate_id": quality_gate_id,
                        "observed_at": observed_at,
                        **asdict(item),
                        "reason_codes": list(item.reason_codes),
                        "source_data_binding_set_id": data_binding_set_id,
                    }
                    for item in ordered_eligibility
                ],
            )
        return ProductionAssetPoolPublication(
            asset_pool_revision_id=asset_pool_revision_id,
            quality_gate_id=quality_gate_id,
            data_binding_set_id=data_binding_set_id,
            release_fingerprint=release_fingerprint,
            eligibility_count=len(ordered_eligibility),
            reused=False,
        )


def _validate_inputs(connection: Any, inputs: tuple[RevisionInput, ...]) -> None:
    identities = {(item.input_kind, item.input_id, item.role) for item in inputs}
    if len(identities) != len(inputs):
        raise ValueError("Dataset revision input lineage contains duplicates")
    for item in inputs:
        if item.ordinal < 0:
            raise ValueError("Dataset input ordinal cannot be negative")
        table, id_column, fingerprint_column = {
            "source_snapshot": (_SOURCE, _SOURCE.c.snapshot_id, _SOURCE.c.content_hash),
            "qualified_import_snapshot": (
                _IMPORT,
                _IMPORT.c.import_snapshot_id,
                _IMPORT.c.content_hash,
            ),
            "dataset_revision": (
                _REVISION,
                _REVISION.c.dataset_revision_id,
                _REVISION.c.revision_fingerprint,
            ),
        }[item.input_kind]
        observed = connection.scalar(
            select(fingerprint_column).select_from(table).where(id_column == item.input_id)
        )
        if observed != item.input_fingerprint:
            raise ValueError(
                "Dataset input identity/fingerprint does not resolve to exact evidence"
            )


def _verify_file(path: Path, expected_hash: str, expected_bytes: int) -> None:
    if not path.is_file() or path.stat().st_size != expected_bytes:
        raise ValueError("Qualified-import payload size differs from its manifest")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected_hash:
        raise ValueError("Qualified-import payload hash differs from its manifest")


def _require_sha256(value: str, *, label: str) -> None:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError(f"{label} hash must be a lowercase SHA-256 value")
