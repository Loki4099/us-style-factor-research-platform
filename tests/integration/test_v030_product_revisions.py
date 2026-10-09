"""Exercise actual run/publication SQL; all test changes roll back."""

import json
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from style_rotation.product.persistence import (
    ProductRecommendationMember,
    ProductRecommendationRecord,
)
from style_rotation.product.runtime import ProductRecommendationService

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("unified", (False, True))
def test_same_day_input_revisions_preserve_old_output_and_fence_publication(unified):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    with engine.connect() as c:
        transaction = c.begin()
        try:

            class SandboxEngine:
                url = engine.url

                @contextmanager
                def begin(self):
                    with c.begin_nested():
                        yield c

            service = object.__new__(ProductRecommendationService)
            service._engine = SandboxEngine()
            row = (
                c.execute(
                    text(
                        "SELECT r.* FROM product.recommendation_head h "
                        "JOIN product.recommendation r USING(product_recommendation_id) "
                        "JOIN product.deployment d "
                        "ON d.deployed_product_version_id=h.product_version_id "
                        "WHERE d.lifecycle_state='active' ORDER BY h.product_version_id LIMIT 1"
                    )
                )
                .mappings()
                .one()
            )
            old_id = row["product_recommendation_id"]
            members = (
                c.execute(
                    text(
                        "SELECT * FROM product.recommendation_member "
                        "WHERE product_recommendation_id=:id ORDER BY member_role,member_key"
                    ),
                    dict(id=old_id),
                )
                .mappings()
                .all()
            )
            document = {
                k: row[k] for k in ProductRecommendationRecord.model_fields if k != "members"
            }
            document["members"] = [
                {k: r[k] for k in ProductRecommendationMember.model_fields} for r in members
            ]
            current = (
                c.execute(
                    text(
                        "SELECT r.asset_pool_revision_id,r.quality_gate_id "
                        "FROM product.product_version v "
                        "JOIN data.asset_pool_head h "
                        "ON product.input_pool_matches("
                        "v.product_version_id,h.asset_pool_revision_id,:unified) "
                        "AND h.usage_profile=:profile JOIN data.asset_pool_release r "
                        "ON r.asset_pool_revision_id=h.asset_pool_revision_id "
                        "WHERE v.product_version_id=:id"
                    ),
                    dict(
                        id=row["product_version_id"],
                        unified=unified,
                        profile="research_backtest" if unified else "production_current",
                    ),
                )
                .mappings()
                .one()
            )
            document.update(current)
            document["product_model_state_id"] = None
            original = ProductRecommendationRecord.model_validate(document)
            binding = SimpleNamespace(
                product_version_id=original.product_version_id, warning_codes=original.warning_codes
            )

            def start(source):
                return service._start_run(
                    binding,
                    decision_session=original.decision_session,
                    asset_pool_revision_id=original.asset_pool_revision_id,
                    input_document={
                        "test_source": source,
                        **(
                            {"unified": {"policy": "candidate_unified_product_inputs_v1"}}
                            if unified
                            else {}
                        ),
                    },
                )

            def publish(run, marker):
                return service._persist_recommendation(
                    binding,
                    product_run_id=run,
                    recommendation=original.model_copy(
                        update={"signal_transformation_fingerprint": marker * 64}
                    ),
                )

            if unified:
                from sqlalchemy.exc import DBAPIError

                with pytest.raises(DBAPIError, match="asset_pool_differs_from_version"):
                    service._start_run(
                        binding,
                        decision_session=original.decision_session,
                        asset_pool_revision_id=original.asset_pool_revision_id,
                        input_document={"test_source": "missing-unified-receipt"},
                    )
                wrong = c.scalar(
                    text(
                        "SELECT asset_pool_revision_id FROM data.asset_pool_head "
                        "WHERE usage_profile='research_backtest' "
                        "AND NOT product.input_pool_matches(:v,asset_pool_revision_id,true) LIMIT 1"
                    ),
                    dict(v=binding.product_version_id),
                )
                assert wrong is not None
                with pytest.raises(DBAPIError, match="asset_pool_differs_from_version"):
                    service._start_run(
                        binding,
                        decision_session=original.decision_session,
                        asset_pool_revision_id=wrong,
                        input_document={
                            "unified": {"policy": "candidate_unified_product_inputs_v1"}
                        },
                    )

            first, reused = start("first")
            assert not reused
            with pytest.raises(ValueError, match="already_active"):
                start("second")
            first_output = publish(first, "a")
            assert first_output != old_id
            assert start("first") == (first, True)
            second, reused = start("second")
            assert second != first and not reused
            second_output = publish(second, "b")
            assert second_output != first_output
            assert (
                c.scalar(
                    text(
                        "SELECT product_recommendation_id FROM product.recommendation_head "
                        "WHERE product_version_id=:id"
                    ),
                    dict(id=binding.product_version_id),
                )
                == second_output
            )
            assert dict(
                c.execute(
                    text(
                        "SELECT * FROM product.recommendation WHERE product_recommendation_id=:id"
                    ),
                    dict(id=old_id),
                )
                .mappings()
                .one()
            ) == dict(row)
            assert (
                c.scalar(
                    text("SELECT status FROM ops.product_run WHERE product_run_id=:id"),
                    dict(id=first),
                )
                == "completed"
            )
            # A new input snapshot may reproduce exactly the existing allocation.
            # Publication must reuse both the recommendation and its immutable members.
            member_count = c.scalar(
                text(
                    "SELECT count(*) FROM product.recommendation_member "
                    "WHERE product_recommendation_id=:id"
                ),
                dict(id=second_output),
            )
            same, reused = start("same-output-new-input")
            assert not reused
            assert publish(same, "b") == second_output
            assert (
                c.scalar(
                    text(
                        "SELECT count(*) FROM product.recommendation_member "
                        "WHERE product_recommendation_id=:id"
                    ),
                    dict(id=second_output),
                )
                == member_count
            )
            assert start("same-output-new-input") == (same, True)
            third, _ = start("third")
            c.execute(
                text(
                    "UPDATE product.recommendation_head SET product_recommendation_id=:old,"
                    "generation=generation+1 WHERE product_version_id=:version"
                ),
                dict(old=first_output, version=binding.product_version_id),
            )
            with pytest.raises(ValueError, match="head_changed"):
                publish(third, "c")
            assert (
                c.scalar(
                    text("SELECT status FROM ops.product_run WHERE product_run_id=:id"),
                    dict(id=third),
                )
                == "running"
            )
            assert (
                c.scalar(
                    text(
                        "SELECT product_recommendation_id FROM product.recommendation_head "
                        "WHERE product_version_id=:id"
                    ),
                    dict(id=binding.product_version_id),
                )
                == first_output
            )
            service._fail_run(third, failure_code="head_changed", error=ValueError("retry"))
            assert start("third") == (third, False)
            assert (
                c.scalar(
                    text("SELECT attempt_count FROM ops.product_run WHERE product_run_id=:id"),
                    dict(id=third),
                )
                == 2
            )
            assert publish(third, "c") not in {first_output, second_output}
        finally:
            transaction.rollback()
    engine.dispose()


def test_candidate_archive_keeps_revision_inputs_and_investment_scopes(tmp_path):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    from style_rotation.product.archive import ProductArchiveService

    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        data = ProductArchiveService(engine, product_root=tmp_path).metadata()
        assert data["ops.product_run"]
        assert all(
            "input_document" in r and "base_recommendation_id" in r for r in data["ops.product_run"]
        )
        assert "product.investment_scope" in data and "product.investment_member" in data
    finally:
        engine.dispose()


def test_product_execution_recovers_orphan_without_stealing_live_owner():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    from datetime import date
    from uuid import uuid4

    from style_rotation.product.run_revision import (
        product_execution,
        require_revision_base,
        start_revision,
    )

    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    with engine.connect() as c:
        transaction = c.begin()
        try:
            version, pool = c.execute(
                text(
                    "SELECT v.product_version_id,h.asset_pool_revision_id "
                    "FROM product.product_version v JOIN product.deployment d "
                    "ON d.deployed_product_version_id=v.product_version_id "
                    "JOIN data.asset_pool_head h "
                    "ON h.activation_channel=v.production_activation_channel "
                    "AND h.usage_profile='production_current' WHERE d.lifecycle_state='active' "
                    "AND NOT EXISTS(SELECT 1 FROM ops.product_run r "
                    "WHERE r.product_version_id=v.product_version_id AND r.status='running') "
                    "ORDER BY v.product_version_id LIMIT 1"
                )
            ).one()
            binding = SimpleNamespace(product_version_id=version, warning_codes=())
            base = c.scalar(
                text(
                    "SELECT product_recommendation_id FROM product.recommendation_head "
                    "WHERE product_version_id=:id"
                ),
                dict(id=version),
            )

            class SandboxEngine:
                url = engine.url

                def connect(self):
                    return engine.connect()

                @contextmanager
                def begin(self):
                    with c.begin_nested():
                        yield c

            sandbox = SandboxEngine()
            inputs = {"test": str(uuid4())}

            def start(owner):
                return start_revision(
                    sandbox,
                    binding,
                    decision_session=date(2026, 9, 30),
                    asset_pool_revision_id=pool,
                    input_document=inputs,
                    lease_owner=owner,
                )

            with product_execution(sandbox, binding) as first_owner:
                run, reused = start(first_owner)
                assert not reused
                with (
                    pytest.raises(ValueError, match="already_active"),
                    product_execution(sandbox, binding),
                ):
                    pytest.fail("a live owner must never be displaced")
                assert (
                    c.scalar(
                        text("SELECT status FROM ops.product_run WHERE product_run_id=:id"),
                        dict(id=run),
                    )
                    == "running"
                )
            # The execution session ended without finishing the row: simulated process death.
            with product_execution(sandbox, binding) as second_owner:
                assert second_owner != first_owner
                assert (
                    c.scalar(
                        text("SELECT failure_code FROM ops.product_run WHERE product_run_id=:id"),
                        dict(id=run),
                    )
                    == "product_execution_interrupted"
                )
                assert start(second_owner) == (run, False)
                with pytest.raises(ValueError, match="owner_changed"):
                    require_revision_base(c, run, base, lease_owner=first_owner)
                assert require_revision_base(c, run, base, lease_owner=second_owner)
                assert (
                    c.scalar(
                        text("SELECT attempt_count FROM ops.product_run WHERE product_run_id=:id"),
                        dict(id=run),
                    )
                    == 2
                )
        finally:
            transaction.rollback()
    engine.dispose()
