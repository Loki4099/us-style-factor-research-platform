"""Refresh the governed VIX production reference without moving research heads."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

from prepare_v026_vix_reference import prepare
from sqlalchemy import create_engine

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.providers.cboe import VIX_HISTORY_URL, CboeVixDailyProvider
from style_rotation.data.refresh.planning import ProviderFetchRequest
from style_rotation.data.vix_binding import register_vix_package


def refresh(*, database_url: str, data_root: Path, required_end: date) -> dict:
    start = date(2007, 1, 1)
    request = ProviderFetchRequest(
        subject_key="vix",
        provider_symbol="VIX",
        start=start,
        end_exclusive=required_end + timedelta(days=1),
        request_fingerprint=sha256_hexdigest({"start": start, "end": required_end}),
    )
    fetched = CboeVixDailyProvider().fetch(request)
    digest = hashlib.sha256(fetched.payload).hexdigest()
    # A new response is immutable evidence; no shared staging summary is overwritten.
    package = (
        data_root
        / "vix-refresh"
        / sha256_hexdigest({"raw": digest, "fetched": fetched.fetched_at, "end": required_end})
    )
    raw = package / "raw" / (digest + ".csv")
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(fetched.payload)
    raw.with_suffix(".json").write_text(
        json.dumps(
            {
                "url": VIX_HISTORY_URL,
                "sha256": digest,
                "fetched_at": fetched.fetched_at.isoformat(),
                "byte_count": len(fetched.payload),
            }
        ),
        encoding="utf-8",
    )
    receipt = prepare(raw, start=start, end=required_end, output=package)
    if date.fromisoformat(receipt["coverage_end"]) < required_end:
        raise ValueError("vix_production_reference_not_current")
    engine = create_engine(database_url)
    try:
        result = register_vix_package(
            engine, package=package, data_root=data_root, profiles=("production_current",)
        )
    finally:
        engine.dispose()
    if not result["pools"]:
        raise ValueError("vix_production_pool_not_available")
    return {
        "status": "production_vix_current",
        "target_session": str(required_end),
        "head_generation": result["pools"][0]["head_generation"],
        **result,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--required-end", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    print(json.dumps(refresh(**vars(args))))


if __name__ == "__main__":
    main()
