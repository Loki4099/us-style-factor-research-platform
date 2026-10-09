import json
from pathlib import Path
from style_rotation.config.contract_release import load_contract_release


def test_candidate_release_closes_all_five_components_without_changing_strategy_formulas():
    root = Path(__file__).resolve().parents[2]
    old = root / "v0.26/contracts"
    new = root / "v0.30/contracts"
    release = load_contract_release(new / "contract_release.v0.30.0.json")
    assert release.contract_version == "0.30.0"
    for kind, keys in [
        ("factors", ["definitions", "catalog", "operator_registry", "input_contract"]),
        (
            "research_methods",
            [
                "models",
                "strategies",
                "strategy_presets",
                "targets",
                "market_timing_methods",
                "backtest_policy",
            ],
        ),
        ("products", ["deployment_candidates", "timing_runtime", "recommendation"]),
    ]:
        a = json.loads((old / f"registries/{kind}.v0.26.0.json").read_bytes())
        b = json.loads((new / f"registries/{kind}.v0.30.0.json").read_bytes())
        for key in keys:
            assert a[key] == b[key], (kind, key)
    data = json.loads((new / "catalogs/data_contracts.v0.30.0.json").read_bytes())
    assert len({p["revision_selection"] for p in data["usage_profiles"]}) == 1
