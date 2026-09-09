"""Run the ordered daily v0.24 mainland ETF production refresh.

This is the single scheduler entry point for mainland ETFs.  The style lane is
published first because its SH510300 observation is the benchmark binding used
by the industry lane.  Each child refresh remains independently idempotent and
fail closed: a failed lane leaves its previous production head active.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_LANES = ("cn_etf_style9_plus_star1", "cn_etf_industry6")


def main() -> int:
    arguments = _parser().parse_args()
    refresh_script = Path(__file__).with_name(
        "refresh_v024_production_asset_pool.py"
    ).resolve()
    for lane in _LANES:
        command = [
            sys.executable,
            str(refresh_script),
            "--database-url",
            arguments.database_url,
            "--lane",
            lane,
            "--object-root",
            str(arguments.object_root),
            "--worker-key",
            arguments.worker_key,
            "--max-workers",
            str(arguments.max_workers),
        ]
        if arguments.target_session is not None:
            command.extend(["--target-session", arguments.target_session])
        if arguments.now is not None:
            command.extend(["--now", arguments.now])
        if arguments.dry_run:
            command.append("--dry-run")
        completed = subprocess.run(
            command,
            check=False,
            cwd=refresh_script.parents[1],
        )
        if completed.returncode != 0:
            return completed.returncode
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Refresh both MigratoryBird v0.24 mainland ETF production lanes"
    )
    parser.add_argument("--database-url", required=True)
    parser.add_argument(
        "--object-root", type=Path, default=Path("data/v024/production-current")
    )
    parser.add_argument("--target-session")
    parser.add_argument("--now", type=_aware_datetime)
    parser.add_argument("--worker-key", default="v024-cn-etf-production-refresh")
    parser.add_argument("--max-workers", type=int, default=8)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def _aware_datetime(value: str) -> str:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("timestamp must include a timezone")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
