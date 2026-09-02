from __future__ import annotations

import json

from sqlalchemy import text

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.current_stock_environment import (
    publish_current_stock_environment,
)


def main() -> int:
    engine = create_postgres_engine(get_settings().database_url)
    try:
        with engine.connect() as connection:
            active = connection.execute(
                text(
                    """
                    SELECT activation.dataset_publication_id,
                           activation.gate_assessment_id
                      FROM data.v023_dataset_channel_activation activation
                     WHERE activation.dataset_key=
                           'us_sp500_historical_daily_free_research_v1'
                       AND activation.channel_key='research_consumable'
                     ORDER BY activation.sequence_number DESC
                     LIMIT 1
                    """
                )
            ).mappings().one()
        publications = publish_current_stock_environment(
            engine,
            dataset_publication_id=active["dataset_publication_id"],
            dataset_gate_assessment_id=active["gate_assessment_id"],
            created_by="current-stock-environment-repair",
        )
        print(
            json.dumps(
                {
                    key: {
                        "evaluation_cohort_version_id": str(
                            value.cohort.evaluation_cohort_version_id
                        ),
                        "evaluation_cohort_runtime_contract_id": str(
                            value.runtime.evaluation_cohort_runtime_contract_id
                        ),
                    }
                    for key, value in publications.items()
                },
                indent=2,
            )
        )
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
