"""Real SQL/session ownership test; only test control records, cleaned explicitly."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.publication_readiness import (
    PublicationNotReady,
    generations,
    publication,
    require_stable,
)

pytestmark = pytest.mark.integration


def test_publication_failure_recovery_scope_fence_and_ownership():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    engine = create_engine(
        json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"]
    )
    key = "test-publication:" + str(uuid4())
    try:
        with pytest.raises(RuntimeError, match="simulated_crash"):
            with publication(engine, key, {key}, {"test-security"}):
                with engine.connect() as c:
                    assert (
                        c.scalar(
                            text("SELECT state FROM ops.data_publication_batch WHERE scope_key=:k"),
                            dict(k=key),
                        )
                        == "publishing"
                    )
                with pytest.raises(PublicationNotReady):
                    with publication(engine, key, {key}, set()):
                        pass
                raise RuntimeError("simulated_crash")
        failed = generations(engine)
        assert failed[key]["state"] == "retry"
        with pytest.raises(PublicationNotReady):
            require_stable(engine, failed, {key}, set())
        require_stable(engine, failed, {"unrelated"}, set())
        with publication(engine, key, {key}, {"test-security"}) as batch:
            batch["references"] = {"prices": "fixed", "status": "fixed"}
        ready = generations(engine)
        assert ready[key]["state"] == "ready"
        assert ready[key]["fence"] == failed[key]["fence"] + 1
        require_stable(engine, ready, {key}, set())
        with pytest.raises(PublicationNotReady):
            require_stable(engine, failed, {key}, set())
        with pytest.raises(PublicationNotReady), publication(engine, key, {key}, set()):
            pass
        assert generations(engine)[key]["state"] == "retry"
    finally:
        with engine.begin() as c:
            c.execute(
                text("DELETE FROM ops.data_publication_batch WHERE scope_key=:k"), dict(k=key)
            )
        engine.dispose()


def test_lost_owner_connection_cannot_publish_from_another_connection():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    from sqlalchemy.exc import DBAPIError

    from style_rotation.data.publication_readiness import _OWNER

    engine = create_engine(
        json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"]
    )
    key = "test-lost-owner:" + str(uuid4())
    rejected = False
    try:
        with pytest.raises((DBAPIError, PublicationNotReady)):
            with publication(engine, key, {key}, set()) as batch:
                owner_pid = _OWNER.get()[3]
                with engine.connect() as observer:
                    assert observer.scalar(
                        text("SELECT pg_terminate_backend(:pid)"), dict(pid=owner_pid)
                    )
                    observer.commit()
                try:
                    # Acquisition constructs its own Engine; fencing must cross it.
                    source_engine = create_engine(engine.url)
                    with source_engine.begin() as writer:
                        writer.execute(
                            text(
                                "UPDATE ops.data_publication_batch SET failure_code='forbidden_write' WHERE scope_key=:key"
                            ),
                            dict(key=key),
                        )
                except PublicationNotReady:
                    rejected = True
                    raise
                batch["references"] = {}
        assert rejected
        assert generations(engine)[key]["state"] != "ready"
        with publication(engine, key, {key}, set()) as recovered:
            recovered["references"] = {"verified": True}
        assert generations(engine)[key]["state"] == "ready"
    finally:
        with engine.begin() as c:
            c.execute(
                text("DELETE FROM ops.data_publication_batch WHERE scope_key=:key"), dict(key=key)
            )
        engine.dispose()


def test_real_consumer_waits_during_related_publication_but_not_unrelated():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    from concurrent.futures import ThreadPoolExecutor
    from style_rotation.product.run_revision import candidate_inputs, _configured_scope
    from style_rotation.product.execution_binding import execution_configuration
    engine = create_engine(json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"])
    key = "test-consumer:" + str(uuid4())
    try:
        with engine.connect() as c:
            row = c.execute(text("SELECT v.product_version_id,v.resolved_configuration FROM product.product_version v JOIN product.deployment d ON d.deployed_product_version_id=v.product_version_id JOIN product.product_definition p ON p.product_definition_id=d.product_definition_id WHERE p.product_key='cn_etf_industry_m_ew3_k1_base'")).mappings().one()
        config = execution_configuration(engine, row["product_version_id"], row["resolved_configuration"])
        channels, securities, *_ = _configured_scope(engine, config)
        before = candidate_inputs(engine, unified=True, configuration=config)
        with ThreadPoolExecutor(max_workers=1) as consumers:
            with publication(engine, key, channels, securities) as batch:
                with pytest.raises(PublicationNotReady):
                    consumers.submit(candidate_inputs, engine, unified=True, configuration=config).result()
                batch["references"] = before
            assert candidate_inputs(engine, unified=True, configuration=config) == before
            with publication(engine, key, {"unrelated-test-channel"}, set()) as batch:
                assert consumers.submit(candidate_inputs, engine, unified=True, configuration=config).result() == before
                batch["references"] = {}
        assert candidate_inputs(engine, unified=True, configuration=config) == before
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM ops.data_publication_batch WHERE scope_key=:key"), dict(key=key))
        engine.dispose()
