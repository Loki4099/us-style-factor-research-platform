from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import platform
import statistics
import sys
import time
import tracemalloc
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from style_rotation.runtime.processing_runtime import (  # noqa: E402
    Panel,
    PanelKey,
    crossover_event,
    maximum_drawdown,
    realized_volatility,
    return_excess_kurtosis,
    return_skewness,
    rolling_mean,
    total_return,
)

Kernel = Callable[[Mapping[PanelKey, Decimal | None]], Panel]


def _panel(*, assets: int, sessions: int) -> Panel:
    if assets < 1 or sessions < 2:
        raise ValueError("assets must be positive and sessions must be at least two")
    first = date(2006, 1, 3)
    result: Panel = {}
    for asset_ordinal in range(assets):
        asset_key = f"ETF-{asset_ordinal:03d}"
        asset_offset = Decimal(asset_ordinal) / Decimal(10)
        for session_ordinal in range(sessions):
            session_date = first + timedelta(days=session_ordinal)
            trend = Decimal(session_ordinal) / Decimal(100)
            cycle = Decimal((session_ordinal * 17 + asset_ordinal * 7) % 101) / Decimal(1000)
            result[(asset_key, session_date)] = Decimal(100) + asset_offset + trend + cycle
    return result


def _kernel(case: str, *, window: int, panel: Panel) -> Kernel:
    if case == "realized_volatility":
        return lambda panel: realized_volatility(panel, window=window)
    if case == "rolling_mean":
        return lambda panel: rolling_mean(panel, window=window)
    if case == "total_return":
        return lambda panel: total_return(panel, window=window)
    if case == "crossover_event":
        rule = {
            "previous": "<=0",
            "current": ">0",
            "event_score": "1",
            "otherwise": "neutral",
        }
        centered = {
            key: (value - Decimal(125) if value is not None else None)
            for key, value in panel.items()
        }
        return lambda _panel: crossover_event(centered, rule=rule)
    if case == "maximum_drawdown":
        return lambda panel: maximum_drawdown(panel, window=window)
    if case == "return_skewness":
        return lambda panel: return_skewness(panel, window=window)
    if case == "return_excess_kurtosis":
        return lambda panel: return_excess_kurtosis(panel, window=window)
    raise ValueError(f"unsupported case: {case}")


def _checksum(panel: Mapping[PanelKey, Decimal | None]) -> str:
    digest = hashlib.sha256()
    for (asset_key, session_date), value in sorted(panel.items()):
        digest.update(asset_key.encode("utf-8"))
        digest.update(b"|")
        digest.update(session_date.isoformat().encode("ascii"))
        digest.update(b"|")
        digest.update(("missing" if value is None else str(value)).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _nearest_rank(values: list[float], percentile: float) -> float:
    if not values:
        raise ValueError("at least one value is required")
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered)))
    return ordered[rank - 1]


def _sample(
    kernel: Kernel, panel: Panel, *, track_python_memory: bool
) -> tuple[dict[str, float | int | None], str]:
    gc.collect()
    if track_python_memory:
        tracemalloc.start()
    cpu_started = time.process_time()
    wall_started = time.perf_counter()
    output = kernel(panel)
    wall_seconds = time.perf_counter() - wall_started
    cpu_seconds = time.process_time() - cpu_started
    peak_bytes: int | None = None
    if track_python_memory:
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return (
        {
            "wall_seconds": wall_seconds,
            "cpu_seconds": cpu_seconds,
            "python_peak_bytes": peak_bytes,
            "output_rows": len(output),
        },
        _checksum(output),
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Offline, deterministic Processing capacity benchmark for v0.23 repair gates."
    )
    parser.add_argument(
        "--case",
        choices=(
            "realized_volatility",
            "rolling_mean",
            "total_return",
            "crossover_event",
            "maximum_drawdown",
            "return_skewness",
            "return_excess_kurtosis",
        ),
        default="realized_volatility",
    )
    parser.add_argument("--assets", type=int, default=20)
    parser.add_argument("--sessions", type=int, default=5238)
    parser.add_argument("--window", type=int, default=60)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--track-python-memory", action="store_true")
    parser.add_argument("--assert-p95-seconds", type=float)
    args = parser.parse_args()
    if args.window < 1 or args.warmups < 0 or args.samples < 1:
        parser.error("window and samples must be positive; warmups cannot be negative")

    panel = _panel(assets=args.assets, sessions=args.sessions)
    kernel = _kernel(args.case, window=args.window, panel=panel)
    for _ in range(args.warmups):
        kernel(panel)

    samples: list[dict[str, float | int | None]] = []
    checksums: set[str] = set()
    for _ in range(args.samples):
        sample, checksum = _sample(kernel, panel, track_python_memory=args.track_python_memory)
        samples.append(sample)
        checksums.add(checksum)
    if len(checksums) != 1:
        raise RuntimeError("benchmark kernel produced nondeterministic output")

    wall = [float(sample["wall_seconds"]) for sample in samples]
    cpu = [float(sample["cpu_seconds"]) for sample in samples]
    result = {
        "schema_version": "v0.23-runtime-capacity-1",
        "case": args.case,
        "shape": {
            "assets": args.assets,
            "sessions": args.sessions,
            "input_rows": len(panel),
            "window": args.window,
        },
        "protocol": {
            "offline": True,
            "warmups": args.warmups,
            "effective_samples": args.samples,
            "p95_method": "nearest_rank_ceil_0.95N",
            "timing_excludes_fixture_and_checksum": True,
            "python_memory_tracking": args.track_python_memory,
        },
        "runtime": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
        },
        "summary": {
            "wall_median_seconds": statistics.median(wall),
            "wall_p95_seconds": _nearest_rank(wall, 0.95),
            "cpu_median_seconds": statistics.median(cpu),
            "python_peak_bytes_max": (
                max(
                    int(sample["python_peak_bytes"])
                    for sample in samples
                    if sample["python_peak_bytes"] is not None
                )
                if args.track_python_memory
                else None
            ),
            "output_checksum": checksums.pop(),
        },
        "samples": samples,
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    if (
        args.assert_p95_seconds is not None
        and result["summary"]["wall_p95_seconds"] > args.assert_p95_seconds
    ):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
