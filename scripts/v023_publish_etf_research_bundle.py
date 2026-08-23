from __future__ import annotations

import json
from dataclasses import asdict

from sqlalchemy import text

from style_rotation.config.settings import get_settings
from style_rotation.data.bundle import publish_data_bundle
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.etf_v7_environment import DATASET_KEY


def main() -> int:
    engine = create_postgres_engine(get_settings().database_url)
    try:
        with engine.connect() as connection:
            market = connection.scalar(
                text(
                    "SELECT artifact_id FROM data.dataset_publication "
                    "WHERE dataset_key=:key AND version_number=2"
                ),
                {"key": DATASET_KEY},
            )
            rate = connection.scalar(
                text(
                    "SELECT artifact_id FROM data.dataset_publication "
                    "WHERE dataset_key='dgs3mo_canonical' AND version_number=1"
                )
            )
            reserve = connection.scalar(
                text(
                    "SELECT artifact_id FROM data.dataset_publication "
                    "WHERE dataset_key='dgs3mo_reserve_return' AND version_number=1"
                )
            )
            calendar = connection.scalar(
                text(
                    "SELECT artifact_id FROM catalog.calendar_version "
                    "WHERE calendar_version_id=(SELECT calendar_version_id "
                    "FROM data.dataset_publication WHERE dataset_key=:key "
                    "AND version_number=2)"
                ),
                {"key": DATASET_KEY},
            )
        if None in {market, rate, reserve, calendar}:
            raise LookupError("ETF research Bundle inputs are incomplete")
        publications = publish_data_bundle(
            engine,
            market,
            rate,
            reserve,
            calendar,
            version_number=2,
            market_dataset_key=DATASET_KEY,
        )
        print(
            json.dumps(
                [
                    {**asdict(item), "artifact_id": str(item.artifact_id)}
                    for item in publications
                ],
                default=str,
                indent=2,
                sort_keys=True,
            )
        )
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
