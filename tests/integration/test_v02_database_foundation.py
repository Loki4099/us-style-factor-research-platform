from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from sqlalchemy.engine import make_url

from style_rotation.persistence.base import SCHEMA_NAMES
from style_rotation.persistence.database import (
    database_status,
    downgrade_database,
    reset_database,
    upgrade_database,
)

DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")


def _reset() -> str:
    assert DATABASE_URL is not None
    database_name = make_url(DATABASE_URL).database
    assert database_name is not None
    reset_database(DATABASE_URL, database_name, "test")
    return DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)


def _insert_published(
    connection: psycopg.Connection[tuple[object, ...]],
    artifact_id: uuid.UUID,
    artifact_key: str,
    semantic_fingerprint: str,
    content_hash: str,
) -> None:
    connection.execute(
        """
        INSERT INTO lineage.artifact (
            artifact_id, artifact_type, artifact_key, version_number, status
        ) VALUES (%s, 'test', %s, 1, 'draft')
        """,
        (artifact_id, artifact_key),
    )
    connection.execute(
        """
        SELECT set_config('style_rotation.status_event_id', %s, true),
               set_config('style_rotation.status_reason', 'test publication', true)
        """,
        (str(uuid.uuid4()),),
    )
    connection.execute(
        """
        UPDATE lineage.artifact
        SET status = 'published', semantic_fingerprint = %s, content_hash = %s,
            published_at = now()
        WHERE artifact_id = %s
        """,
        (semantic_fingerprint, content_hash, artifact_id),
    )


@pytest.mark.integration
@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_empty_database_migrates_to_one_clean_v022_m1_head() -> None:
    psycopg_url = _reset()
    assert DATABASE_URL is not None
    status = database_status(DATABASE_URL)
    assert status.current_revision == "20260812_78_v022_snapshot_ctx"
    assert status.head_revisions == ("20260812_78_v022_snapshot_ctx",)
    assert status.present_schemas == SCHEMA_NAMES
    assert status.missing_schemas == ()

    with psycopg.connect(psycopg_url) as connection:
        schemas = {
            row[0]
            for row in connection.execute(
                "SELECT schema_name FROM information_schema.schemata"
            ).fetchall()
        }
        assert set(SCHEMA_NAMES).issubset(schemas)
        public_tables = connection.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchall()
        assert public_tables == [("alembic_version",)]
        assert connection.execute("SELECT to_regclass('ops.backup_record')").fetchone() == (
            "ops.backup_record",
        )
        m7_tables = connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='experiment' AND table_name IN ("
            "'v022_research_configuration_snapshot','v022_configuration_direct_input',"
            "'v022_common_evaluation_panel','v022_common_evaluation_panel_member',"
            "'v022_result_evidence_snapshot')"
        ).fetchone()
        assert m7_tables == (5,)
        suite_identity_tables = connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='experiment' AND table_name IN ("
            "'v022_evaluation_matrix_policy','v022_evaluation_matrix_policy_context',"
            "'v022_research_suite','v022_research_suite_branch','v022_research_cell',"
            "'v022_research_suite_graph_run_binding')"
        ).fetchone()
        assert suite_identity_tables == (6,)
        strategy_preset_tables = connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='strategy' AND table_name IN ("
            "'v022_strategy_parameter_preset_definition',"
            "'v022_strategy_parameter_preset_version',"
            "'v022_compiled_strategy_branch_preset_binding')"
        ).fetchone()
        assert strategy_preset_tables == (3,)
        execution_context_tables = connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='workspace' AND table_name IN ("
            "'v022_compiled_execution_data_context',"
            "'v022_compiled_execution_data_input')"
        ).fetchone()
        assert execution_context_tables == (2,)
        defense_package_tables = connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='defense' AND table_name IN ("
            "'v022_timing_policy_family','v022_timing_policy_variant',"
            "'v022_timing_policy_version','v022_allocation_policy_family',"
            "'v022_allocation_policy_variant','v022_allocation_policy_version',"
            "'v022_allocation_policy_member',"
            "'v022_defense_package_policy_binding',"
            "'v022_defense_package_supported_asset_set',"
            "'v022_compiled_defense_execution_context',"
            "'v022_compiled_defense_execution_data_input')"
        ).fetchone()
        assert defense_package_tables == (11,)
        snapshot_context_tables = connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='experiment' AND table_name="
            "'v022_configuration_execution_context_binding'"
        ).fetchone()
        assert snapshot_context_tables == (1,)


@pytest.mark.integration
@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_lineage_constraints_and_restrict_foreign_keys_are_enforced() -> None:
    psycopg_url = _reset()
    parent_id = uuid.uuid4()
    child_id = uuid.uuid4()
    dependency_id = uuid.uuid4()

    with psycopg.connect(psycopg_url) as connection:
        _insert_published(connection, parent_id, "parent", "a" * 64, "b" * 64)
        connection.execute(
            """
            INSERT INTO lineage.artifact (
                artifact_id, artifact_type, artifact_key, version_number, status
            ) VALUES (%s, 'test', 'child', 1, 'draft')
            """,
            (child_id,),
        )
        connection.execute(
            """
            INSERT INTO lineage.artifact_dependency (
                artifact_dependency_id, artifact_id, depends_on_artifact_id, role
            ) VALUES (%s, %s, %s, 'input')
            """,
            (dependency_id, child_id, parent_id),
        )
        connection.execute(
            """
            SELECT set_config('style_rotation.status_event_id', %s, true),
                   set_config('style_rotation.status_reason', 'test publication', true)
            """,
            (str(uuid.uuid4()),),
        )
        connection.execute(
            """
            UPDATE lineage.artifact SET status = 'published', semantic_fingerprint = %s,
                content_hash = %s, published_at = now() WHERE artifact_id = %s
            """,
            ("c" * 64, "d" * 64, child_id),
        )

        connection.execute("SAVEPOINT restrict_check")
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            connection.execute("DELETE FROM lineage.artifact WHERE artifact_id = %s", (parent_id,))
        connection.execute("ROLLBACK TO SAVEPOINT restrict_check")

        connection.execute("SAVEPOINT self_check")
        with pytest.raises(psycopg.DatabaseError):
            connection.execute(
                """
                INSERT INTO lineage.artifact_dependency (
                    artifact_dependency_id, artifact_id, depends_on_artifact_id, role
                ) VALUES (%s, %s, %s, 'invalid')
                """,
                (uuid.uuid4(), child_id, child_id),
            )
        connection.execute("ROLLBACK TO SAVEPOINT self_check")

        connection.execute("SAVEPOINT hash_check")
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                """
                INSERT INTO lineage.artifact (
                    artifact_id, artifact_type, artifact_key, version_number, status,
                    semantic_fingerprint
                ) VALUES (%s, 'test', 'bad-hash', 1, 'draft', 'bad')
                """,
                (uuid.uuid4(),),
            )
        connection.execute("ROLLBACK TO SAVEPOINT hash_check")

        connection.rollback()


@pytest.mark.integration
@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_ops_engine_and_run_constraints_are_enforced() -> None:
    psycopg_url = _reset()
    artifact_id = uuid.uuid4()
    engine_definition_id = uuid.uuid4()
    engine_version_id = uuid.uuid4()
    run_attempt_id = uuid.uuid4()
    fingerprint = "f" * 64

    with psycopg.connect(psycopg_url) as connection:
        connection.execute(
            """
            INSERT INTO lineage.artifact (
                artifact_id, artifact_type, artifact_key, version_number, status
            ) VALUES (%s, 'test', 'test-engine-v1', 1, 'draft')
            """,
            (artifact_id,),
        )
        connection.execute(
            """
            INSERT INTO ops.engine_definition (
                engine_definition_id, engine_key, name, engine_type
            ) VALUES (%s, 'test-engine', 'Test Engine', 'test')
            """,
            (engine_definition_id,),
        )
        connection.execute(
            """
            INSERT INTO ops.engine_version (
                engine_version_id, engine_definition_id, artifact_id, version_number,
                semantic_version, git_commit, dependency_lock_hash, schema_revision,
                configuration_hash, numerical_environment
            ) VALUES (%s, %s, %s, 1, '0.2.0', 'test', %s,
                      '20260802_01_v02_foundation', %s, '{}'::jsonb)
            """,
            (engine_version_id, engine_definition_id, artifact_id, "3" * 64, "4" * 64),
        )
        connection.execute(
            """
            SELECT set_config('style_rotation.status_event_id', %s, true),
                   set_config('style_rotation.status_reason', 'test publication', true)
            """,
            (str(uuid.uuid4()),),
        )
        connection.execute(
            """
            UPDATE lineage.artifact
            SET status = 'published', semantic_fingerprint = %s, content_hash = %s,
                published_at = now()
            WHERE artifact_id = %s
            """,
            ("1" * 64, "2" * 64, artifact_id),
        )
        connection.execute(
            """
            INSERT INTO ops.run_attempt (
                run_attempt_id, engine_version_id, run_type, request_fingerprint,
                attempt_number, status
            ) VALUES (%s, %s, 'test', %s, 1, 'queued')
            """,
            (run_attempt_id, engine_version_id, fingerprint),
        )

        connection.execute("SAVEPOINT status_check")
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "UPDATE ops.run_attempt SET status = 'unknown' WHERE run_attempt_id = %s",
                (run_attempt_id,),
            )
        connection.execute("ROLLBACK TO SAVEPOINT status_check")

        connection.execute("SAVEPOINT duplicate_check")
        with pytest.raises(psycopg.errors.UniqueViolation):
            connection.execute(
                """
                INSERT INTO ops.run_attempt (
                    run_attempt_id, engine_version_id, run_type, request_fingerprint,
                    attempt_number, status
                ) VALUES (%s, %s, 'test', %s, 1, 'queued')
                """,
                (uuid.uuid4(), engine_version_id, fingerprint),
            )
        connection.execute("ROLLBACK TO SAVEPOINT duplicate_check")

        connection.execute("SAVEPOINT definition_check")
        with pytest.raises(psycopg.DatabaseError):
            connection.execute(
                "UPDATE ops.engine_definition SET name = 'changed' WHERE engine_definition_id = %s",
                (engine_definition_id,),
            )
        connection.execute("ROLLBACK TO SAVEPOINT definition_check")

        connection.rollback()


@pytest.mark.integration
@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_migration_can_downgrade_to_base_and_upgrade_again() -> None:
    _reset()
    assert DATABASE_URL is not None
    downgrade_database(DATABASE_URL, "base")
    downgraded = database_status(DATABASE_URL)
    assert downgraded.current_revision is None
    assert downgraded.missing_schemas == SCHEMA_NAMES

    upgrade_database(DATABASE_URL)
    upgraded = database_status(DATABASE_URL)
    assert upgraded.current_revision == "20260812_78_v022_snapshot_ctx"
    assert upgraded.missing_schemas == ()


@pytest.mark.integration
@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_snapshot_context_migration_rejects_preexisting_shallow_composed_snapshot() -> None:
    psycopg_url = _reset()
    assert DATABASE_URL is not None
    downgrade_database(DATABASE_URL, "20260812_77_v022_defense_package")

    release_artifact_id = uuid.uuid4()
    component_artifact_id = uuid.uuid4()
    graph_artifact_id = uuid.uuid4()
    snapshot_artifact_id = uuid.uuid4()
    release_id = uuid.uuid4()
    graph_id = uuid.uuid4()
    snapshot_id = uuid.uuid4()
    branch_id = uuid.uuid4()
    with psycopg.connect(psycopg_url) as connection:
        connection.execute("SET session_replication_role=replica")
        for ordinal, (artifact_id, artifact_type, artifact_key) in enumerate(
            (
                (release_artifact_id, "v022_catalog_release", "precondition-release"),
                (
                    component_artifact_id,
                    "v022_defense_timing_version",
                    "precondition-timing",
                ),
                (graph_artifact_id, "v022_compiled_research_graph", "precondition-graph"),
                (
                    snapshot_artifact_id,
                    "v022_research_configuration_snapshot",
                    "precondition-snapshot",
                ),
            )
        ):
            connection.execute(
                """
                INSERT INTO lineage.artifact (
                  artifact_id,artifact_type,artifact_key,version_number,status,
                  semantic_fingerprint,content_hash,published_at
                ) VALUES (%s,%s,%s,1,'published',%s,%s,now())
                """,
                (
                    artifact_id,
                    artifact_type,
                    artifact_key,
                    format(ordinal + 1, "x") * 64,
                    format(ordinal + 5, "x") * 64,
                ),
            )
        connection.execute(
            """
            INSERT INTO workspace.v022_catalog_release (
              catalog_release_id,artifact_id,publisher_authorization_id,
              release_key,version_number,contract_version,processing_stage_count,
              release_fingerprint,source_manifest_hash,publisher_actor,published_at
            ) VALUES (%s,%s,%s,'precondition-release',1,'v0.22.0',3,%s,%s,'test',now())
            """,
            (release_id, release_artifact_id, uuid.uuid4(), "9" * 64, "a" * 64),
        )
        connection.execute(
            """
            INSERT INTO workspace.v022_catalog_release_component (
              catalog_release_id,component_artifact_id,component_kind,
              component_key,component_version,ordinal,component_fingerprint
            ) VALUES (
              %s,%s,'defense_timing_version','precondition-timing',1,0,%s
            )
            """,
            (release_id, component_artifact_id, "2" * 64),
        )
        connection.execute(
            """
            INSERT INTO workspace.compiled_research_graph (
              compiled_research_graph_id,artifact_id,graph_fingerprint,
              contract_version,compiler_version,catalog_release_id,
              asset_context_fingerprint,resolved_data_binding_fingerprint,
              frequency,normalized_graph,node_count,occurrence_count,edge_count,
              projection_count,aggregation_instance_count,strategy_branch_count
            ) VALUES (
              %s,%s,%s,'v0.22.0','precondition-test',%s,%s,%s,'weekly',
              '{}'::jsonb,0,1,0,0,1,1
            )
            """,
            (graph_id, graph_artifact_id, "b" * 64, release_id, "c" * 64, "d" * 64),
        )
        connection.execute(
            """
            INSERT INTO experiment.v022_research_configuration_snapshot (
              configuration_snapshot_id,artifact_id,compiled_research_graph_id,
              compiled_strategy_branch_id,configuration_fingerprint,
              semantic_identity_document,provenance_document,display_document
            ) VALUES (%s,%s,%s,%s,%s,'{}'::jsonb,'{}'::jsonb,'{}'::jsonb)
            """,
            (snapshot_id, snapshot_artifact_id, graph_id, branch_id, "e" * 64),
        )
        connection.execute("SET session_replication_role=origin")

    with pytest.raises(
        Exception,
        match="Cannot grandfather a composed Configuration Snapshot",
    ):
        upgrade_database(DATABASE_URL)
    assert database_status(DATABASE_URL).current_revision == (
        "20260812_77_v022_defense_package"
    )
    with psycopg.connect(psycopg_url) as connection:
        assert connection.execute(
            "SELECT to_regclass("
            "'experiment.v022_configuration_execution_context_binding')"
        ).fetchone() == (None,)
