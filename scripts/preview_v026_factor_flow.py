"""Loopback-only S5 browser acceptance with governed synthetic fixtures, no database."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import uvicorn

from style_rotation.api.app import create_app
from style_rotation.data.asset_pool import AssetPoolSelectableAsset, AssetPoolSelectableCatalog
from style_rotation.experiment.framework_session import FrameworkSessionService
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.signal.materialization import SignalMaterializationService
from tests.unit.test_v024_wp6_api_contract import _Reader
from tests.unit.test_v026_factor_data import system

ROOT = Path(__file__).resolve().parents[1]


def main():
    if load_factor_registry().catalog is None:
        raise RuntimeError("Set STYLE_ROTATION_CANDIDATE_MANIFEST to the v0.26 candidate manifest")
    output = ROOT / "reports/v0.26/s5-browser-fixture"
    output.mkdir(parents=True, exist_ok=True)
    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(max_workers=1) as lane:
        data, boundary, frames, _, _, _ = system.__wrapped__(patch, output)
        for role in ("valuation_market", "benchmark_market"):
            frames[role]["open_adj"] = frames[role].close_adj
        original = boundary.load_dataset

        def load(pool, **kwargs):
            kwargs["start"] = kwargs.get("start") or pool.coverage_start
            kwargs["end"] = kwargs.get("end") or pool.coverage_end
            return original(pool, **kwargs)

        def assets(*, activation_channel, profile):
            pool = boundary.resolve(activation_channel=activation_channel, profile=profile)
            return AssetPoolSelectableCatalog(
                asset_pool_revision_id=pool.asset_pool_revision_id,
                activation_channel=activation_channel,
                release_fingerprint=pool.release_fingerprint,
                items=tuple(
                    AssetPoolSelectableAsset(
                        security_sid=s.security_sid,
                        security_key=s.security_key,
                        symbol=s.security_key.split(":")[-1].upper(),
                        name="S5 synthetic fixture " + s.name,
                        instrument_family=s.instrument_family,
                        market_key=s.market_key,
                        venue_mic=s.venue_mic,
                        currency=s.currency,
                        calendar_key=s.calendar_key,
                        available_from=pool.coverage_start,
                        available_to=pool.coverage_end,
                        interval_count=1,
                        currently_available=True,
                    )
                    for s in pool.asset_states
                    if s.population_available
                ),
            )

        boundary.load_dataset = load
        boundary.list_selectable_assets = assets
        service = FrameworkSessionService(
            boundary,
            data._contexts,
            data._factors,
            SignalMaterializationService(cache_root=output / "signals"),
            data_root=output,
            execution_lane=lane,
        )
        app = create_app(
            _Reader(),
            asset_pools=boundary,
            framework_sessions=service,
            static_directory=ROOT / "frontend/dist",
        )
        uvicorn.run(app, host="127.0.0.1", port=8026, access_log=False)


if __name__ == "__main__":
    main()
