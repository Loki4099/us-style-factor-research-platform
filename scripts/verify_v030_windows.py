"""Read-only candidate API and automatic-window acceptance checks."""

import json
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from style_rotation.experiment.framework_session import FrameworkDraft
from style_rotation.runtime.application import compose_candidate
from style_rotation.runtime.pipeline_worker import research_selection


def main():
    root = Path(__file__).resolve().parents[1]
    app = compose_candidate(acquire_runtime_lease=False)
    results = []
    with TestClient(app) as client:
        freshness = client.get("/api/v2/data-freshness")
        assert freshness.status_code == 200, freshness.text
        for product in app.state.product_management.list():
            if product.lifecycle_state != "active":
                continue
            binding = app.state.product_recommendations._binding(product.product_key)
            config = binding.configuration
            draft = FrameworkDraft(
                selection=research_selection(config["framework_selection"]),
                maximum_signal_age_days=config.get("maximum_signal_age_days", 10),
            )
            window = app.state.framework_sessions.window(draft)
            explicit = app.state.framework_sessions.window(
                draft.model_copy(update={"start": window.start, "end": window.end})
            )
            assert window == explicit
            rolling = client.get(f"/api/v2/products/{product.product_key}/rolling-backtest")
            assert rolling.status_code in (200, 404), rolling.text
            document = rolling.json() if rolling.status_code == 200 else None
            results.append(
                dict(
                    product_key=product.product_key,
                    earliest_legal_start=str(window.start),
                    latest_allowed_end=str(window.end),
                    history_start=str(window.history_start),
                    rolling_end=document["coverage_end"] if document else None,
                    rolling_market_current=document.get("market_current") if document else False,
                )
            )
    report = dict(
        verified_at=datetime.now(UTC).isoformat(),
        products=results,
        product_count=len(results),
        freshness=freshness.json(),
        formal_service_switched=False,
    )
    path = root / "reports/v0.30/p1/window-verification.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(dict(products=len(results), all_default_windows_resolved=True)))


if __name__ == "__main__":
    main()
