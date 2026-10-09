import os
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from style_rotation.runtime.application import compose_candidate

pytestmark = pytest.mark.integration


def test_candidate_lifespan_owns_worker_and_cli_composition_does_not(monkeypatch):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    factory = Mock()
    monkeypatch.setattr("style_rotation.runtime.local_pipeline.LocalPipeline", factory)
    app = compose_candidate(acquire_runtime_lease=False, auto_update=True)
    with TestClient(app) as client:
        factory.return_value.start.assert_called_once()
        response = client.get("/api/v2/data-freshness")
        assert response.status_code == 200
        reviews = response.json()["unified_status_reviews"]
        assert len(reviews) == 4
        stock = next(r for r in reviews if r["lane"] == "us_stock_sp500")
        assert stock["summary"]["missing_status_identities"] > 0
        assert stock["inventory_only"] and "gaps" not in stock
        client.get("/api/v2/data-freshness")
        factory.return_value.start.assert_called_once()
        factory.return_value.close.assert_not_called()
    factory.return_value.close.assert_called_once()
    factory.reset_mock()
    app = compose_candidate(acquire_runtime_lease=False, auto_update=False)
    with TestClient(app):
        factory.assert_not_called()
