from __future__ import annotations

import argparse
import gc
import hashlib
import json
import platform
import sys
import tempfile
import tracemalloc
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pandas as pd
from benchmark_v024_model_runtime import FACTOR_IDS, _inputs
from benchmark_v024_model_runtime import _Publisher as BenchmarkPublisher

from style_rotation.experiment.run_context import ResolvedRunInputs
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
    load_factor_dataset,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp4-factor-pipeline.v0.24.json"


def _mixed_inputs(*, sessions: int, stocks: int, etfs: int) -> ResolvedRunInputs:
    return _inputs(
        session_count=sessions,
        asset_count=stocks + etfs,
        etf_count=etfs,
    )


def _benchmark(*, sessions: int, stocks: int, etfs: int) -> dict[str, object]:
    inputs = _mixed_inputs(sessions=sessions, stocks=stocks, etfs=etfs)
    request = FactorMaterializationRequest(definition_ids=FACTOR_IDS)
    with tempfile.TemporaryDirectory(prefix="migratorybird-wp4-factor-") as directory:
        service = FactorMaterializationService(
            BenchmarkPublisher(), factor_root=Path(directory) / "factors"
        )
        gc.collect()
        tracemalloc.start()
        cold_started = perf_counter()
        cold = service.materialize(inputs, request)
        cold_seconds = perf_counter() - cold_started
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        warm_started = perf_counter()
        warm = service.materialize(inputs, request)
        warm_seconds = perf_counter() - warm_started

        read_started = perf_counter()
        first_read = load_factor_dataset(warm, "factor_value_daily")
        first_read_seconds = perf_counter() - read_started
        cached_read_started = perf_counter()
        second_read = load_factor_dataset(warm, "factor_value_daily")
        cached_read_seconds = perf_counter() - cached_read_started

    if cold.evaluation_stats is None or warm.evaluation_stats is not None:
        raise AssertionError("cold/warm Factor evaluation contract differs")
    if cold.dataset_revision_ids != warm.dataset_revision_ids:
        raise AssertionError("exact repeat did not reuse Factor Series revisions")
    if not first_read.equals(second_read):
        raise AssertionError("cached Factor assembly changed rows")
    return {
        "cold_seconds": cold_seconds,
        "warm_exact_reuse_seconds": warm_seconds,
        "first_assembled_read_seconds": first_read_seconds,
        "cached_assembled_read_seconds": cached_read_seconds,
        "tracemalloc_peak_bytes": peak_bytes,
        "tracemalloc_peak_mib": peak_bytes / 1024**2,
        "factor_rows": sum(item.row_count for item in cold.datasets),
        "selected_read_rows": len(first_read),
        "partitions": sum(item.partition_count for item in cold.datasets),
        "evaluation_stats": asdict(cold.evaluation_stats),
        "revision_ids": tuple(str(item) for item in cold.dataset_revision_ids),
        "row_checksum": hashlib.sha256(
            pd.util.hash_pandas_object(first_read, index=False).values.tobytes()
        ).hexdigest(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark the v0.24 Factor pipeline at S&P 500 history plus ETF scale"
    )
    parser.add_argument("--sessions", type=int, default=756)
    parser.add_argument("--stocks", type=int, default=623)
    parser.add_argument("--etfs", type=int, default=20)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    if args.sessions < 304 or args.stocks < 1 or args.etfs < 0:
        parser.error("sessions >= 304, stocks >= 1 and etfs >= 0 are required")

    result = _benchmark(sessions=args.sessions, stocks=args.stocks, etfs=args.etfs)
    document = {
        "schema": "migratory_bird.wp4_factor_pipeline_benchmark.v1",
        "release_key": "MigratoryBird-v0.24",
        "recorded_at": datetime.now(UTC).isoformat(),
        "scope": {
            "work_package": "WP4.4",
            "purpose": "grid, shared-DAG, immutable partition and request-read evidence",
            "non_authority": "observational performance evidence, not a business contract",
        },
        "environment": {
            "python": sys.version,
            "platform": platform.platform(),
        },
        "fixture": {
            "sessions": args.sessions,
            "stocks": args.stocks,
            "etfs": args.etfs,
            "panel_rows": args.sessions * (args.stocks + args.etfs),
            "factor_definition_ids": FACTOR_IDS,
        },
        "result": result,
    }
    encoded = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(encoded, encoding="utf-8")
    print(f"wrote {output.relative_to(ROOT)}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
