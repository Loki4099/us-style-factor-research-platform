from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.runtime.incremental_runtime import PriorPartition


@dataclass(frozen=True, slots=True)
class ProcessingDamageState:
    base_execution_fingerprint: str
    execution_fingerprint: str
    damage_generation_identity: str | None
    damaged_partition_hashes: frozenset[str]
    prior_partitions: tuple[PriorPartition, ...]

    @property
    def damaged(self) -> bool:
        return self.damage_generation_identity is not None


def resolve_processing_damage(
    engine: Engine, *, base_execution_fingerprint: str
) -> ProcessingDamageState:
    """Resolve append-only damage for one logical Processing execution only."""

    with engine.connect() as connection:
        events = tuple(
            connection.execute(
                text(
                    """
                    WITH related_run AS (
                      SELECT node_run_id
                        FROM processing.node_run
                       WHERE execution_fingerprint=:base
                      UNION
                      SELECT node_run_id
                        FROM processing.v023_node_execution_attempt
                       WHERE base_execution_fingerprint=:base
                    )
                    SELECT DISTINCT event.invalidation_fingerprint,
                           event.partition_key_hash
                      FROM related_run
                      JOIN processing.node_run_output output USING (node_run_id)
                      JOIN ops.v023_payload_invalidation_event event
                        ON event.payload_manifest_id=output.payload_manifest_id
                     ORDER BY event.invalidation_fingerprint
                    """
                ),
                {"base": base_execution_fingerprint},
            ).mappings()
        )
        if not events:
            return ProcessingDamageState(
                base_execution_fingerprint,
                base_execution_fingerprint,
                None,
                frozenset(),
                (),
            )
        latest_run = connection.scalar(
            text(
                """
                SELECT run.node_run_id
                  FROM processing.node_run run
                  LEFT JOIN processing.v023_node_execution_attempt attempt
                    ON attempt.node_run_id=run.node_run_id
                 WHERE run.status='completed'
                   AND (run.execution_fingerprint=:base OR
                        attempt.base_execution_fingerprint=:base)
                 ORDER BY run.completed_at DESC,run.created_at DESC
                 LIMIT 1
                """
            ),
            {"base": base_execution_fingerprint},
        )
        prior_rows = (
            ()
            if latest_run is None
            else tuple(
                connection.execute(
                    text(
                        """
                        SELECT plan.partition_key_hash,
                               plan.source_revision_fingerprint,
                               link.payload_partition_id
                          FROM processing.node_run_partition plan
                          JOIN processing.node_run_output output
                            ON output.node_run_id=plan.node_run_id
                          JOIN data.payload_manifest_partition link
                            ON link.payload_manifest_id=output.payload_manifest_id
                          JOIN data.payload_partition partition
                            ON partition.payload_partition_id=link.payload_partition_id
                           AND partition.partition_key->>'partition_key_hash'=
                               plan.partition_key_hash
                         WHERE plan.node_run_id=:run
                         ORDER BY plan.partition_key_hash
                        """
                    ),
                    {"run": latest_run},
                ).mappings()
            )
        )
    event_fingerprints = tuple(str(row["invalidation_fingerprint"]) for row in events)
    generation = sha256_hexdigest(
        {
            "base_execution_fingerprint": base_execution_fingerprint,
            "invalidation_events": event_fingerprints,
        }
    )
    execution = sha256_hexdigest(
        {
            "base_execution_fingerprint": base_execution_fingerprint,
            "damage_generation_identity": generation,
        }
    )
    return ProcessingDamageState(
        base_execution_fingerprint,
        execution,
        generation,
        frozenset(str(row["partition_key_hash"]) for row in events),
        tuple(
            PriorPartition(
                str(row["partition_key_hash"]),
                str(row["source_revision_fingerprint"]),
                str(row["payload_partition_id"]),
            )
            for row in prior_rows
        ),
    )


def record_node_execution_attempt(
    engine: Engine,
    *,
    node_run_id: uuid.UUID,
    damage: ProcessingDamageState,
) -> None:
    if not damage.damaged:
        return
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO processing.v023_node_execution_attempt (
                  node_run_id,base_execution_fingerprint,damage_generation_identity
                ) VALUES (:run,:base,:generation)
                ON CONFLICT (node_run_id) DO NOTHING
                """
            ),
            {
                "run": node_run_id,
                "base": damage.base_execution_fingerprint,
                "generation": damage.damage_generation_identity,
            },
        )
