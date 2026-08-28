from __future__ import annotations

import argparse
import uuid

from sqlalchemy import text

from style_rotation.config.settings import get_settings
from style_rotation.experiment.result_interval_publication import (
    ResultIntervalDiagnosticPublicationService,
)
from style_rotation.persistence.session import create_postgres_engine


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill interval diagnostics from frozen current Result Evidence."
    )
    parser.add_argument("--evidence-id", action="append", default=[])
    arguments = parser.parse_args()
    engine = create_postgres_engine(get_settings().database_url)
    requested = tuple(uuid.UUID(value) for value in arguments.evidence_id)
    if requested:
        evidence_ids = requested
    else:
        with engine.connect() as connection:
            evidence_ids = tuple(
                connection.scalars(
                    text(
                        """
                        SELECT evidence.result_evidence_snapshot_id
                          FROM experiment.v022_result_evidence_snapshot evidence
                          JOIN lineage.artifact artifact
                            ON artifact.artifact_id=evidence.artifact_id
                           AND artifact.status='published'
                          LEFT JOIN experiment.v023_result_interval_diagnostic diagnostic
                            ON diagnostic.result_evidence_snapshot_id=
                               evidence.result_evidence_snapshot_id
                         WHERE diagnostic.result_interval_diagnostic_id IS NULL
                         ORDER BY evidence.created_at,evidence.result_evidence_snapshot_id
                        """
                    )
                )
            )
    service = ResultIntervalDiagnosticPublicationService(engine)
    for evidence_id in evidence_ids:
        publication = service.publish(evidence_id)
        print(
            f"{evidence_id} {publication.result_interval_diagnostic_id} "
            f"reused={publication.reused}"
        )


if __name__ == "__main__":
    main()
