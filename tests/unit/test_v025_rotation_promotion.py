from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import (
    JSON,
    Column,
    Date,
    DateTime,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.types import TypeDecorator

from style_rotation.catalog.products import ProductRegistry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.product import promotion, rotation_promotion
from style_rotation.product.persistence import ProductDefinitionSeed
from style_rotation.product.promotion import (
    ProductPromotionError,
    ProductPromotionRequest,
    ProductPromotionService,
    _PreparedPromotion,
)
from style_rotation.product.rotation_promotion import (
    RotationPromotionRequest,
    _validate_parent,
    restore_timing_product_binding,
    timing_configuration_from_version,
)
from style_rotation.product.runtime import ProductRecommendationError, _draft_from_configuration
from style_rotation.product.timing import (
    TIMING_METADATA,
    ProductTimingConfiguration,
    ProductTimingStore,
)
from style_rotation.product.timing_evidence import TimingEvidenceStore, capture_timing_evidence
from tests.unit.test_v024_product_persistence import _evidence, _version_identity
from tests.unit.test_v025_timing_evidence import completed  # noqa: F401
from tests.unit.test_v025_timing_integration import CANDIDATE


class _SQLiteUUID(TypeDecorator):
    impl = String(36)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return str(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return uuid.UUID(value) if value is not None else None


class _SQLiteDate(TypeDecorator):
    impl = Date
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return date.fromisoformat(value) if isinstance(value, str) else value


class _SQLiteTimestamp(TypeDecorator):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


@pytest.fixture
def storage(tmp_path, monkeypatch):
    """Exercise real transactions with portable copies, not PostgreSQL DDL certification."""
    metadata = MetaData()
    for name in ("_DEFINITION", "_VERSION", "_EVIDENCE", "_PARTITION"):
        original = getattr(promotion, name)
        columns = []
        for column in original.columns:
            datatype = column.type
            if isinstance(datatype, JSONB):
                datatype = JSON()
            elif isinstance(datatype, UUID):
                datatype = _SQLiteUUID()
            elif isinstance(datatype, DateTime):
                datatype = _SQLiteTimestamp()
            elif isinstance(datatype, Date):
                datatype = _SQLiteDate()
            columns.append(
                Column(
                    column.name,
                    datatype,
                    primary_key=column.primary_key,
                    nullable=column.nullable,
                    server_default=column.server_default,
                )
            )
        constraints = [
            UniqueConstraint(*(column.name for column in constraint.columns))
            for constraint in original.constraints
            if isinstance(constraint, UniqueConstraint)
        ]
        table = Table(original.name, metadata, *columns, *constraints, schema="product")
        monkeypatch.setattr(promotion, name, table)
        if name in {"_VERSION", "_EVIDENCE", "_PARTITION"}:
            monkeypatch.setattr(rotation_promotion, name, table)
    engine = create_engine(
        f"sqlite:///{tmp_path / 'promotion.db'}",
        execution_options={"schema_translate_map": {"product": None}},
    )
    metadata.create_all(engine)
    TIMING_METADATA.create_all(engine)
    yield engine
    engine.dispose()


def _prepared(version):
    evidence = _evidence().model_copy(
        update={"resolved_configuration": version.resolved_configuration}
    )
    version = version.model_copy(
        update={"product_research_evidence_fingerprint": evidence.evidence_fingerprint}
    )
    return _PreparedPromotion(
        evidence,
        version,
        uuid.uuid5(uuid.NAMESPACE_URL, f"definition:{version.stable_product_key}"),
        uuid.uuid5(uuid.NAMESPACE_URL, f"version:{version.semantic_fingerprint}"),
        uuid.uuid5(uuid.NAMESPACE_URL, f"evidence:{version.semantic_fingerprint}"),
    )


def _pair(completed, tmp_path):  # noqa: F811
    snapshot, inputs = completed
    archive = capture_timing_evidence(
        snapshot, source_experiment_run_id=snapshot.result.cells[0].experiment_run_id, inputs=inputs
    )
    store = TimingEvidenceStore(tmp_path / "evidence")
    store.save(archive)
    parent_seed = (
        ProductRegistry.model_validate_json(
            (CANDIDATE / "registries/products.v0.25.0.json").read_bytes()
        )
        .deployment_candidates[0]
        .parent
    )
    # Storage-only fixture uses the synthetic archive's actual schedule and release.
    parent_seed = parent_seed.model_copy(update={"frequency": archive.schedule.schedule_key})
    version = _version_identity(stable_product_key="parent_fixture").model_copy(
        update={
            "contract_release_sha256": archive.contract_release_sha256,
            "decision_schedule_key": archive.schedule.schedule_key,
            "resolved_configuration": {
                "rotation_parent": parent_seed.model_dump(mode="json"),
                "rotation_promotion": {"role": "parent"},
            },
        }
    )
    parent = _prepared(version)
    config = ProductTimingConfiguration(
        product_version_id=uuid.UUID(int=0),
        contract_release_sha256=archive.contract_release_sha256,
        method=archive.method,
        factor_definition_id=archive.input_binding.factor_definition_id,
        anchor_security=archive.input_binding.anchor_security,
        anchor_security_sid=uuid.uuid4(),
        parent_source="cross_sectional",
        parent_schedule=archive.schedule.schedule_key,
        parent_configuration_fingerprint=sha256_hexdigest(parent_seed.model_dump(mode="json")),
        history_start_session=archive.events[0].observation.session_date,
    )
    document = {
        "rotation_promotion": {"role": "overlay"},
        "market_timing": {
            "configuration": config.model_dump(mode="json", exclude={"product_version_id"}),
            "parent_product_version_id": str(parent.product_version_id),
            "rotation_parent": parent_seed.model_dump(mode="json"),
            "research_evidence_fingerprint": archive.fingerprint,
            "overlay_fingerprint": archive.overlay_fingerprint,
            "input_activation_channel": "production_cn_etf_style9_plus_star1",
        },
    }
    overlay = _prepared(
        version.model_copy(
            update={"stable_product_key": "overlay_fixture", "resolved_configuration": document}
        )
    )
    return parent, overlay, store


def _persist(service, prepared):
    return service._persist(
        prepared,
        ProductDefinitionSeed(
            product_key=prepared.version.stable_product_key,
            display_name=prepared.version.stable_product_key,
        ),
    )


def test_promotion_persists_parent_and_timing_then_restores(storage, completed, tmp_path):  # noqa: F811
    parent, overlay, archive = _pair(completed, tmp_path)
    service = ProductPromotionService(storage, product_root=tmp_path / "products")
    _persist(service, parent)
    result = _persist(service, overlay)
    assert not result.reused
    assert _persist(service, overlay).reused
    config = ProductTimingStore(storage).configuration(overlay.product_version_id)
    assert config == timing_configuration_from_version(overlay.product_version_id, overlay.version)
    binding = restore_timing_product_binding(
        storage, overlay.product_version_id, evidence_store=archive
    )
    assert binding.parent_product_version_id == parent.product_version_id
    assert binding.product_key == "overlay_fixture"
    assert ProductTimingStore(storage).read(binding.product_version_id) is None


def test_promotion_transaction_rolls_back_every_owned_row(
    storage,
    completed,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    parent, overlay, _ = _pair(completed, tmp_path)
    service = ProductPromotionService(storage, product_root=tmp_path / "products")
    _persist(service, parent)
    original = ProductTimingStore.register_on_connection

    def fail(connection, configuration, **kwargs):
        original(connection, configuration, **kwargs)
        raise RuntimeError("injected after timing insert")

    monkeypatch.setattr(ProductTimingStore, "register_on_connection", staticmethod(fail))
    with pytest.raises(RuntimeError, match="injected"):
        _persist(service, overlay)
    with storage.connect() as connection:
        for name, identifier in (
            ("_VERSION", "product_version_id"),
            ("_EVIDENCE", "product_version_id"),
        ):
            table = getattr(promotion, name)
            assert (
                connection.execute(
                    select(table).where(table.c[identifier] == overlay.product_version_id)
                ).first()
                is None
            )
        config = TIMING_METADATA.tables["product.timing_configuration"]
        assert connection.execute(select(config)).first() is None
        assert (
            connection.execute(
                select(promotion._DEFINITION).where(
                    promotion._DEFINITION.c.product_key == "overlay_fixture"
                )
            ).first()
            is None
        )
    monkeypatch.setattr(ProductTimingStore, "register_on_connection", staticmethod(original))
    assert not _persist(service, overlay).reused


def test_missing_parent_cannot_leave_an_overlay_version(storage, completed, tmp_path):  # noqa: F811
    _, overlay, _ = _pair(completed, tmp_path)
    with pytest.raises(ProductPromotionError, match="parent_version_is_absent"):
        _persist(ProductPromotionService(storage, product_root=tmp_path), overlay)
    with storage.connect() as connection:
        assert connection.execute(select(promotion._VERSION)).first() is None


def test_timing_product_cannot_run_through_unscaled_legacy_path():
    with pytest.raises(ProductRecommendationError, match="daily_timing_runtime"):
        _draft_from_configuration({"market_timing": {}})


def test_repromotion_cannot_silently_recreate_missing_timing_state(storage, completed, tmp_path):  # noqa: F811
    parent, overlay, _ = _pair(completed, tmp_path)
    service = ProductPromotionService(storage, product_root=tmp_path)
    _persist(service, parent)
    _persist(service, overlay)
    table = TIMING_METADATA.tables["product.timing_configuration"]
    with storage.begin() as connection:
        connection.execute(table.delete())
    with pytest.raises(ValueError, match="configuration_is_absent"):
        _persist(service, overlay)
    with storage.connect() as connection:
        assert connection.execute(select(table)).first() is None


def test_candidate_entry_rejects_old_release_before_any_write(
    frozen_v024_runtime, completed, tmp_path  # noqa: F811
):
    snapshot, inputs = completed
    root = tmp_path / "not_created"
    with pytest.raises(ProductPromotionError, match="exact_candidate_run_context"):
        ProductPromotionService(object(), product_root=root).promote_rotation(
            snapshot,
            ProductPromotionRequest(
                definition=ProductDefinitionSeed(
                    product_key="rotation_fixture", display_name="fixture"
                ),
                source_experiment_run_id=snapshot.result.cells[0].experiment_run_id,
                user_confirmation=True,
            ),
            rotation=RotationPromotionRequest(
                manifest_path=CANDIDATE / "contract_release.v0.25.0.json",
                candidate_key="CN_ETF_INDUSTRY_M_EW5_K2_NATR20_F0",
                role="overlay",
            ),
            inputs=inputs,
        )
    assert not root.exists()


def test_restore_rejects_changed_parent_payload(storage, completed, tmp_path):  # noqa: F811
    parent, overlay, archive = _pair(completed, tmp_path)
    service = ProductPromotionService(storage, product_root=tmp_path)
    _persist(service, parent)
    _persist(service, overlay)
    with storage.begin() as connection:
        connection.execute(
            promotion._VERSION.update()
            .where(promotion._VERSION.c.product_version_id == parent.product_version_id)
            .values(resolved_configuration={"rotation_parent": {}})
        )
    with pytest.raises(ProductPromotionError, match="payload_is_corrupt"):
        restore_timing_product_binding(storage, overlay.product_version_id, evidence_store=archive)


def test_existing_timing_conflict_rolls_back_new_product(storage, completed, tmp_path):  # noqa: F811
    parent, overlay, _ = _pair(completed, tmp_path)
    service = ProductPromotionService(storage, product_root=tmp_path)
    _persist(service, parent)
    config = timing_configuration_from_version(overlay.product_version_id, overlay.version)
    conflicting = config.model_copy(update={"anchor_security_sid": uuid.uuid4()})
    ProductTimingStore(storage).register(conflicting)
    with pytest.raises(ValueError, match="immutable"):
        _persist(service, overlay)
    assert ProductTimingStore(storage).configuration(overlay.product_version_id) == conflicting
    with storage.connect() as connection:
        assert (
            connection.execute(
                select(promotion._VERSION).where(
                    promotion._VERSION.c.product_version_id == overlay.product_version_id
                )
            ).first()
            is None
        )


@pytest.mark.parametrize("changed", [None, "assets", "direction", "order", "model", "top_k"])
def test_frozen_parent_recipe_is_verified(changed):
    frozen = (
        ProductRegistry.model_validate_json(
            (CANDIDATE / "registries/products.v0.25.0.json").read_bytes()
        )
        .deployment_candidates[0]
        .parent
    )
    sids = tuple(uuid.uuid4() for _ in frozen.security_allowlist)
    states = [
        SimpleNamespace(security_sid=sid, security_key=key)
        for sid, key in zip(sids, frozen.security_allowlist, strict=True)
    ]
    context = SimpleNamespace(
        security_asset_states=states,
        available_security_sids=sids,
        asset_selection_mode="all_pool",
        market_keys=("CN",),
        instrument_families=("etf",),
    )
    model = SimpleNamespace(
        family_key=frozen.model_family_key,
        training_preset_key=None,
        target_key=None,
        dimension_keys=(),
    )
    request = SimpleNamespace(
        variant_key="cross_section_rank_top_k_etf",
        preset_key=f"k{frozen.top_k}",
        research_mode="formal",
        defense_variant_key="none",
    )
    cell = SimpleNamespace(
        strategy=SimpleNamespace(
            source_model_request=model,
            request=request,
            schedule=SimpleNamespace(schedule_key=frozen.frequency),
        )
    )
    bindings = tuple(
        {
            "source_factor_definition_id": key,
            "axis": "security_panel",
            "ordered_transform_document": [
                {"transform": "cs_rank", "direction": 1},
                {"transform": "signed_view", "direction": 1},
            ],
        }
        for key in frozen.factor_definition_ids
    )
    if changed == "assets":
        states.pop()
    elif changed == "direction":
        bindings[0]["ordered_transform_document"][0]["direction"] = -1
    elif changed == "order":
        bindings = tuple(reversed(bindings))
    elif changed == "model":
        model.training_preset_key = "invented"
    elif changed == "top_k":
        request.preset_key = "k99"
    if changed is None:
        _validate_parent(frozen, cell, SimpleNamespace(context=context), bindings)
    else:
        with pytest.raises(ProductPromotionError, match="rotation_parent"):
            _validate_parent(frozen, cell, SimpleNamespace(context=context), bindings)
