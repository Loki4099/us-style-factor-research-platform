"""Exercise the complete candidate in a separate process; never override active components."""

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from style_rotation.factor.library_api import factor_definition_detail, factor_library_page
from tests.unit.test_v026_factor_data import compute, system

ROOT = Path(__file__).resolve().parents[2]
KEY = "context.vix_spy_annualized_variance_gap.w21"


def verify_candidate(path):
    with pytest.MonkeyPatch.context() as patch:
        setup = system.__wrapped__(patch, path)
        frames = setup[2]
        frames["implied_volatility"]["known_at"] = pd.to_datetime(
            frames["implied_volatility"].session_date, utc=True
        ) + pd.Timedelta(days=1)
        plan, result = compute(setup, [KEY])
        rows = result[KEY].rows()
        spy = frames["benchmark_market"].close_adj
        vix = frames["implied_volatility"].close_reference
        expected = (vix / 100) ** 2 - 252 * np.log(spy / spy.shift(1)).pow(2).rolling(21).mean()
        np.testing.assert_allclose(rows.value, expected.iloc[1265:], atol=1e-12)
        assert (
            pd.to_datetime(rows.known_at, utc=True).to_numpy()
            >= frames["implied_volatility"].known_at.iloc[1265:].to_numpy()
        ).all()
        assert result[KEY].entry.output == "market_series"
        assert "security_sid" not in rows
        assert setup[0].materialize(plan)[0].materialization.reused
        detail = factor_definition_detail(KEY)
        assert "100" in detail.formula_display.formula_plain
        assert "252" in detail.formula_display.formula_plain
        assert "21" in detail.formula_display.formula_plain
        assert "小数年化方差" in detail.taxonomy.caveats_zh[0]
        page = factor_library_page(scope="context", limit=200)
        assert KEY in {d.definition_id for d in page.items}
        assert "context.VIX_RV21_VARIANCE_GAP" not in {d.definition_id for d in page.items}
        # An old saved experiment can still read its original definition.
        assert factor_definition_detail("context.VIX_RV21_VARIANCE_GAP").source_formula.startswith(
            "Mean("
        )


def test_candidate_formula_storage_availability_and_display(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; "
            "from tests.unit.test_v026_variance_gap import verify_candidate; "
            "verify_candidate(Path(sys.argv[1]))",
            str(tmp_path),
        ],
        cwd=ROOT,
        env={
            **os.environ,
            "STYLE_ROTATION_CANDIDATE_MANIFEST": str(
                ROOT / "v0.26/contracts/contract_release.v0.26.0.json"
            ),
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
