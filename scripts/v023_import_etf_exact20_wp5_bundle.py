from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.v023.etf_exact20_environment import Exact20EtfEnvironmentService


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_inventory(bundle: Path) -> dict[str, object]:
    inventory = json.loads(
        (bundle / "release/object-inventory.v1.json").read_text(encoding="utf-8")
    )
    for item in inventory["objects"]:
        path = bundle / item["path"]
        if not path.is_file() or path.stat().st_size != item["byte_count"]:
            raise ValueError(f"bundle object missing/size mismatch: {item['path']}")
        if _sha256(path) != item["sha256"]:
            raise ValueError(f"bundle object SHA256 mismatch: {item['path']}")
    return inventory


def _preflight(engine) -> dict[str, object]:
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM lineage.artifact) artifacts,"
                    "(SELECT count(*) FROM data.dataset_publication WHERE dataset_key="
                    "'us_etf_daily_market_canonical' AND version_number=6) old5,"
                    "(SELECT count(*) FROM data.daily_bar WHERE dataset_publication_id="
                    "'528886d4-42ed-4564-a079-80379a82812b') old5_rows,"
                    "(SELECT count(*) FROM data.dataset_publication WHERE dataset_key="
                    "'us_etf_daily_market_exact20') exact20"
                )
            )
            .mappings()
            .one()
        )
        work_mem = connection.exec_driver_sql("SHOW work_mem").scalar_one()
    if int(row["old5"]) != 1 or int(row["old5_rows"]) != 27035:
        raise ValueError("target preflight requires frozen formal old5 baseline")
    if int(row["exact20"]) not in (0, 1):
        raise ValueError("target contains ambiguous exact20 publication")
    return {
        "server_work_mem": str(work_mem),
        "cohort_transaction_work_mem": "64MB",
        "persistent_server_setting_changed": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify and import exact20 WP5 bundle")
    parser.add_argument("--bundle-root", type=Path, required=True)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--created-by", default="codex-etf-exact20-wp5-bundle")
    args = parser.parse_args()
    bundle = args.bundle_root.resolve()
    inventory = _verify_inventory(bundle)
    engine = create_engine(args.database_url)
    preflight = _preflight(engine)
    if args.verify_only:
        print(
            json.dumps({"verified_objects": inventory["object_count"], **preflight}, sort_keys=True)
        )
        return 0
    result = Exact20EtfEnvironmentService(engine, project_root=bundle).publish(
        created_by=args.created_by
    )
    print(
        json.dumps(
            {"publication": result.to_dict(), "preflight": preflight}, default=str, sort_keys=True
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
