from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.v023.etf_canonical import (
    Exact20CanonicalBuilder,
    reconcile_formal_old_five,
    verify_canonical_artifact,
)
from style_rotation.v023.etf_manifest import load_exact20_etf_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build exact-20 Canonical from WP1 Raw")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("v0.23/manifests/us_etf_exact20_v1.json"),
    )
    parser.add_argument(
        "--raw-artifact",
        type=Path,
        default=Path("v0.23/artifacts/etf_exact20_raw_wp1"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("v0.23/artifacts/etf_exact20_canonical_wp2"),
    )
    parser.add_argument(
        "--formal-old-five-csv",
        type=Path,
        default=Path("artifacts/etf_exact20_formal_exports/v023_wp2_formal_old5.readonly.csv"),
    )
    args = parser.parse_args()
    manifest = load_exact20_etf_manifest(args.manifest)
    batch = json.loads((args.raw_artifact / "batch.v1.json").read_text(encoding="utf-8"))
    built = Exact20CanonicalBuilder(
        raw_artifact=args.raw_artifact,
        output=args.output,
        manifest=manifest,
    ).build()
    verified = verify_canonical_artifact(
        args.output,
        manifest=manifest,
        raw_batch_fingerprint=batch["batch_fingerprint"],
    )
    reconciliation = reconcile_formal_old_five(args.output, args.formal_old_five_csv)
    reconciliation_path = args.output / "old5-reconciliation.v1.json"
    reconciliation_path.write_text(
        json.dumps(reconciliation, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (args.output / "verification.v1.json").write_text(
        json.dumps(verified, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "dataset_fingerprint": built["dataset_fingerprint"],
                "verification": verified,
                "old5_reconciliation": {
                    "overlap_rows": reconciliation["overlap_rows"],
                    "resolution_count": len(reconciliation["resolutions"]),
                    "unresolved_difference_count": reconciliation["unresolved_difference_count"],
                },
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
