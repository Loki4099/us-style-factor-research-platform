"""Call the single refresh implementation with v0.30 raw and fact storage."""

from __future__ import annotations

import sys
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine

from style_rotation.data.ingestion.facts import persist_canonical
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.pipeline import LakeSnapshots, RawFirstProvider
from style_rotation.data.ingestion.repository import IngestionRepository

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


def refresh_lane(
    database_url: str,
    output_root: Path,
    lane: str,
    *,
    target: Any = None,
    recheck_current: bool = False,
) -> int:
    from importlib import import_module

    main = import_module("refresh_v024_production_asset_pool").main

    if not output_root.resolve().is_relative_to(
        Path("C:/ProgramData/MigratoryBird/v030").resolve()
    ):
        raise ValueError("continuous refresh requires the isolated v0.30 output root")
    engine = create_engine(database_url)
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    args = [
        "--database-url",
        database_url,
        "--lane",
        lane,
        "--object-root",
        str(output_root / "asset-data/production-current"),
        "--worker-key",
        "v030-independent-worker",
        "--max-workers",
        "4",
    ]
    if lane.startswith("cn_"):
        args += ["--history-start", "2012-05-28"]
    if target is not None:
        args += ["--target-session", str(target)]
    import threading

    from sqlalchemy import text

    stopped = threading.Event()
    heartbeat_thread = None

    def observe(run: Any) -> None:
        nonlocal heartbeat_thread

        def renew() -> None:
            while not stopped.wait(30):
                with engine.begin() as connection:
                    connection.execute(
                        text("""UPDATE ops.data_refresh_run
                        SET lease_expires_at=now()+interval '5 minutes'
                        WHERE data_refresh_run_id=:id AND lease_owner=:owner
                          AND fencing_token=:fence AND status='running'"""),
                        dict(id=run.run_id, owner=run.lease_owner, fence=run.fencing_token),
                    )

        heartbeat_thread = threading.Thread(target=renew, daemon=True)
        heartbeat_thread.start()

    try:
        return int(
            main(
                args,
                snapshot_factory=lambda *_a, **_k: LakeSnapshots(repo),
                provider_factory=lambda market: RawFirstProvider(repo, market),
                normalized_observer=partial(persist_canonical, repo),
                run_observer=observe,
                allow_member_observation_failure=True,
                recheck_current=recheck_current,
            )
        )
    finally:
        stopped.set()
        if heartbeat_thread is not None:
            heartbeat_thread.join(timeout=35)
        engine.dispose()


class PublishedRefresh:
    """Consume accepted releases; acquisition is owned by the independent worker."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine

    def ensure_current(self, activation_channel: Any) -> Any:
        from style_rotation.data.asset_pool import AssetPoolService
        from style_rotation.data.production import PRODUCTION_LANES
        from style_rotation.data.refresh.production_current import ProductionCurrentRefreshResult

        lane = next(
            k for k, v in PRODUCTION_LANES.items() if v.activation_channel == activation_channel
        )
        pool = AssetPoolService(self.engine).resolve(
            profile="production_current", activation_channel=activation_channel
        )
        return ProductionCurrentRefreshResult(
            lane,
            activation_channel,
            str(pool.coverage_end),
            "accepted_release",
            pool.head_generation or 0,
            0,
        )


def expected_session(market: Any, now: Any = None) -> Any:
    from datetime import UTC, datetime
    from importlib import import_module

    _target_calendar = import_module("refresh_v024_production_asset_pool")._target_calendar

    return _target_calendar(now or datetime.now(UTC), None, market_key=market)[0]


def refresh_vix(database_url: str, output_root: Path, target: Any) -> dict[str, Any]:
    """Capture official reference bytes in the lake, then reuse the governed VIX publisher."""
    import hashlib
    import json
    from datetime import UTC, date, datetime, timedelta
    from importlib import import_module
    from tempfile import TemporaryDirectory

    import httpx

    from style_rotation.data.ingestion.providers import capture_http
    from style_rotation.data.providers.cboe import VIX_HISTORY_URL
    from style_rotation.data.vix_binding import register_vix_package

    if output_root.resolve() != Path("C:/ProgramData/MigratoryBird/v030").resolve():
        raise ValueError("isolated_v030_output_required")
    engine = create_engine(database_url)
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    try:
        with httpx.Client(follow_redirects=True) as client:
            _, raw, status = capture_http(
                repo,
                client=client,
                url=VIX_HISTORY_URL,
                series_key="cboe_vix_daily",
                subject_key="vix",
            )
        if status != 200:
            raise ValueError("cboe_reference_upstream_failed")
        staging = output_root / "reference-staging"
        staging.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="vix-", dir=staging) as directory:
            package = Path(directory)
            digest = hashlib.sha256(raw.payload).hexdigest()
            source = package / "raw" / (digest + ".csv")
            source.parent.mkdir()
            source.write_bytes(raw.payload)
            source.with_suffix(".json").write_text(
                json.dumps(
                    dict(
                        url=VIX_HISTORY_URL,
                        sha256=digest,
                        fetched_at=raw.fetched_at.isoformat(),
                        byte_count=len(raw.payload),
                    )
                ),
                encoding="utf-8",
            )
            receipt = import_module("prepare_v026_vix_reference").prepare(
                source, start=date(2007, 1, 1), end=target, output=package
            )
            # Publish every quality-approved fact actually received. Source freshness
            # is reported separately; consumers enforce their own required dates.
            result = register_vix_package(
                engine,
                package=package,
                data_root=output_root / "asset-data",
                profiles=("production_current",),
                snapshot_factory=lambda *_a, **_k: LakeSnapshots(repo),
            )
            publication = dict(
                result,
                coverage_end=receipt["coverage_end"],
                requested_end=str(target),
                source_current=date.fromisoformat(receipt["coverage_end"]) >= target,
                availability_partition=receipt["availability_partition"],
            )
            if not publication["source_current"]:
                from style_rotation.data.references import VixAvailabilityPending

                next_at = receipt["availability_partition"]["next_available_at"]
                retry_at = (
                    datetime.fromisoformat(next_at)
                    if next_at
                    else datetime.now(UTC) + timedelta(minutes=15)
                )
                raise VixAvailabilityPending(retry_at, publication)
            return publication
    finally:
        engine.dispose()
