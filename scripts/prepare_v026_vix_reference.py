"""Build an immutable VIX research data package; never connect to a database or activate pools."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.providers.cboe import VIX_HISTORY_URL, CboeVixDailyProvider
from style_rotation.data.references import parse_cboe_vix_payload
from style_rotation.data.refresh.planning import ProviderFetchRequest
from style_rotation.data.revision.contracts import publish_dataset_revision
from style_rotation.data.revision.quality import assess_dataset_revision

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.26/s4-reference-data"


def prepare(raw_path: Path, *, start: date, end: date, output: Path = OUT) -> dict:
    payload = raw_path.read_bytes()
    evidence = json.loads(raw_path.with_suffix(".json").read_text(encoding="utf-8"))
    content_hash = hashlib.sha256(payload).hexdigest()
    if evidence["sha256"] != content_hash or evidence["url"] != VIX_HISTORY_URL:
        raise ValueError("vix_source_evidence_mismatch")
    frame = parse_cboe_vix_payload(
        payload,
        start=start,
        end=end,
        source_as_of_at=datetime.fromisoformat(evidence["fetched_at"]),
        available_only=True,
    )
    partition = frame.attrs["availability_partition"]
    # The provider names the source "vix"; the frozen factor input contract
    # reads the daily dataset subject "vix_daily". Publish that exact identity.
    frame = frame.rename(index={"vix": "vix_daily"}, level="series_key")
    contract = DataContractsCatalog.model_validate_json(
        (ROOT / "v0.26/contracts/catalogs/data_contracts.v0.26.0.json").read_text(encoding="utf-8")
    )
    dataset = next(d for d in contract.datasets if d.key == "reference_market_daily")
    if list(frame.reset_index()) != [f.name for f in dataset.fields]:
        raise ValueError("vix_dataset_schema_mismatch")
    cleaning = {
        "parser": "cboe_vix_daily_v1",
        "availability": "next_ny_calendar_day_midnight",
        "price_unit": "annualized_volatility_percentage_points",
        "synthetic_fill": False,
        "dataset_subject_key": "vix_daily",
    }
    manifest = publish_dataset_revision(
        object_root=output / "objects",
        manifest_root=output / "manifests",
        dataset_key="reference_market_daily",
        domain="reference_market_daily",
        subject_identity="series_key",
        time_axis="session_date",
        frame=frame,
        generation_fingerprint=sha256_hexdigest(
            {"raw": evidence, "cleaning": cleaning, "start": start, "end": end}
        ),
        schema_fingerprint=sha256_hexdigest(dataset.model_dump(mode="json")),
        cleaning_version_fingerprint=sha256_hexdigest(cleaning),
        source_identity_by_subject={"vix_daily": (content_hash,)},
    )
    quality = assess_dataset_revision(manifest=manifest, frame=frame.reset_index())
    if quality.blocker_count:
        raise ValueError("vix_dataset_quality_blocked")
    report = {
        "status": "prepared_not_registered_or_activated",
        "source": evidence,
        "availability_partition": partition,
        "coverage_start": str(manifest.coverage_start),
        "coverage_end": str(manifest.coverage_end),
        "rows": len(frame),
        "revision_fingerprint": manifest.revision_fingerprint,
        "quality": asdict(quality),
        "cleaning": cleaning,
        "binding_recipe": {
            "native_universe_key": "sp500_historical_free_research",
            "dataset_role": "implied_volatility",
            "series_key": "vix_daily",
            "source_subject_key": "vix",
            "factor_input_subject_key": "vix_daily",
            "source_series_key": "cboe_vix_daily",
            "dataset_key": "reference_market_daily",
        },
        "limitations": [
            "Retrospective snapshot, not vendor historical vintages",
            "Conservative observation availability is distinct from source download time",
            "Production dataset registration, pool binding and refresh activation belong to S6",
        ],
    }
    (output / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2007, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 9, 17))
    args = parser.parse_args()
    raw = args.raw
    if raw is None:
        request = ProviderFetchRequest(
            subject_key="vix",
            provider_symbol="VIX",
            start=args.start,
            end_exclusive=args.end + timedelta(days=1),
            request_fingerprint=sha256_hexdigest({"start": args.start, "end": args.end}),
        )
        fetched = CboeVixDailyProvider().fetch(request)
        content_hash = hashlib.sha256(fetched.payload).hexdigest()
        raw = OUT / "raw" / (content_hash + ".csv")
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_bytes(fetched.payload)
        raw.with_suffix(".json").write_text(
            json.dumps(
                {
                    "url": VIX_HISTORY_URL,
                    "sha256": content_hash,
                    "fetched_at": fetched.fetched_at.isoformat(),
                    "byte_count": len(fetched.payload),
                },
                indent=2,
            )
        )
    report = prepare(raw, start=args.start, end=args.end)
    print(
        json.dumps(
            {k: report[k] for k in ("status", "coverage_start", "coverage_end", "rows")},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
