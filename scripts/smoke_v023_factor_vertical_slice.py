from __future__ import annotations

import argparse
import ctypes
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import text

from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.expression_runtime import ExpressionRuntime
from style_rotation.v023.factor_library_catalog import build_factor_library_manifest
from style_rotation.v023.market_input_adapter import load_market_input_batch

DEFAULT_DATASET = UUID("e844cea7-56ee-5c1d-a729-009ce4c132ab")
DEFAULT_OUTPUT = Path("v0.23/evidence/factor_library_vertical_slice.v0.23.0.json")
SELECTED_OUTPUTS = ("KMID", "ROC5", "BETA5", "RSQR5", "RESI5", "CORD5")


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the v0.23 real-data factor vertical slice")
    parser.add_argument(
        "--database-url",
        default="postgresql+psycopg://style_rotation:style_rotation@127.0.0.1:5432/style_rotation",
    )
    parser.add_argument("--dataset", type=UUID, default=DEFAULT_DATASET)
    parser.add_argument("--start", default="2007-01-01")
    parser.add_argument("--end", default="2007-06-30")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--all-alpha", action="store_true")
    args = parser.parse_args()

    engine = create_postgres_engine(args.database_url)
    with engine.connect() as connection:
        asset_ids = tuple(
            row[0]
            for row in connection.execute(
                text(
                    """
                    SELECT asset_id
                      FROM data.dataset_coverage
                     WHERE dataset_publication_id=:dataset
                     ORDER BY subject_key,asset_id
                    """
                ),
                {"dataset": args.dataset},
            )
        )
    started = perf_counter()
    load_started = perf_counter()
    batch = load_market_input_batch(
        engine,
        dataset_publication_id=args.dataset,
        asset_ids=asset_ids,
        coverage_start=args.start,
        coverage_end=args.end,
    )
    input_load_seconds = perf_counter() - load_started
    definitions = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "qlib_alpha158_no_vwap_v0_9_7"
        and (args.all_alpha or item.display_name in SELECTED_OUTPUTS)
    )
    processing_started = perf_counter()
    result = ExpressionRuntime(batch.inputs).evaluate_definitions(definitions)
    processing_seconds = perf_counter() - processing_started
    elapsed = perf_counter() - started
    output_evidence = []
    for definition in definitions:
        values = result.outputs[definition.definition_id]
        finite = values[np.isfinite(values)]
        output_evidence.append(
            {
                "definition_id": definition.definition_id,
                "expression_fingerprint": definition.expression_fingerprint,
                "row_count": len(values),
                "finite_count": len(finite),
                "missing_count": int(values.isna().sum()),
                "checksum": _series_checksum(values),
            }
        )
    document = {
        "schema_version": "v0.23.factor_library_vertical_slice.v1",
        "status": "passed",
        "dataset_publication_id": str(args.dataset),
        "coverage_start": args.start,
        "coverage_end": args.end,
        "asset_count": batch.asset_count,
        "input_row_count": batch.row_count,
        "selected_output_count": len(definitions),
        "elapsed_seconds": elapsed,
        "input_load_seconds": input_load_seconds,
        "processing_seconds": processing_seconds,
        "peak_working_set_bytes": _peak_working_set_bytes(),
        "runtime_stats": {
            "unique_nodes": result.stats.unique_nodes,
            "cache_hits": result.stats.cache_hits,
            "requested_outputs": result.stats.requested_outputs,
        },
        "outputs": output_evidence,
    }
    expected_output_count = 157 if args.all_alpha else len(SELECTED_OUTPUTS)
    if batch.asset_count != 20 or len(definitions) != expected_output_count:
        raise SystemExit("vertical slice did not resolve exact20 assets and selected outputs")
    if any(item["finite_count"] == 0 for item in output_evidence):
        raise SystemExit("vertical slice produced an entirely missing output")
    args.output.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(document, ensure_ascii=False, sort_keys=True))


def _series_checksum(series: pd.Series) -> str:
    normalized = series.sort_index().astype("float64")
    hashes = pd.util.hash_pandas_object(normalized, index=True).to_numpy()
    return sha256(hashes.tobytes()).hexdigest()


def _peak_working_set_bytes() -> int | None:
    """Return the OS-reported process peak RSS on Windows, otherwise unsupported."""
    if not hasattr(ctypes, "windll"):
        return None
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    get_current_process = ctypes.windll.kernel32.GetCurrentProcess
    get_current_process.restype = ctypes.c_void_p
    process = get_current_process()
    get_process_memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
    get_process_memory_info.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_ProcessMemoryCounters),
        ctypes.c_ulong,
    ]
    get_process_memory_info.restype = ctypes.c_int
    succeeded = get_process_memory_info(
        process, ctypes.byref(counters), counters.cb
    )
    return int(counters.PeakWorkingSetSize) if succeeded else None


if __name__ == "__main__":
    main()
