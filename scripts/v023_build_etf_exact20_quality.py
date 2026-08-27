from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.data.etf.manifest import load_exact20_etf_manifest
from style_rotation.data.etf.quality import Exact20QualityBuilder, verify_quality_artifact


def main() -> int:
    parser = argparse.ArgumentParser(description="Build offline exact-20 ETF Quality")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("v0.23/manifests/us_etf_exact20_v1.json"),
    )
    parser.add_argument(
        "--canonical",
        type=Path,
        default=Path("v0.23/artifacts/etf_exact20_canonical_wp2"),
    )
    parser.add_argument(
        "--formal-calendar-csv",
        type=Path,
        default=Path("artifacts/etf_exact20_formal_exports/v023_wp3_formal_xnys_v5.readonly.csv"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("v0.23/artifacts/etf_exact20_quality_wp3"),
    )
    args = parser.parse_args()
    report = Exact20QualityBuilder(
        canonical_artifact=args.canonical,
        manifest=load_exact20_etf_manifest(args.manifest),
        formal_calendar_csv=args.formal_calendar_csv,
        output=args.output,
    ).build()
    verification = verify_quality_artifact(args.output)
    (args.output / "verification.v1.json").write_text(
        json.dumps(verification, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "quality_fingerprint": report["quality_fingerprint"],
                "gate_status": report["gate_status"],
                "error_count": report["error_count"],
                "review_count": report["review_count"],
                "unresolved_review_count": report["unresolved_review_count"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if report["gate_status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
