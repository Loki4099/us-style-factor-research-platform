from __future__ import annotations

from datetime import date
from typing import cast

import pytest
from sqlalchemy import Engine

from style_rotation.v022.experiment_identity import (
    CommonEvaluationPanelService,
    EvidenceClass,
    PanelObservation,
)


def _service() -> CommonEvaluationPanelService:
    return CommonEvaluationPanelService(cast(Engine, object()))


def test_common_panel_rejects_empty_mask_before_database_access() -> None:
    with pytest.raises(ValueError, match="cannot be empty"):
        _service().publish(
            evidence_class="walk_forward_backtest",
            observations=(),
            panel_document={},
        )


def test_common_panel_requires_unique_canonical_order() -> None:
    first = PanelObservation(date(2026, 7, 29), "IWD")
    second = PanelObservation(date(2026, 7, 29), "IWF")
    with pytest.raises(ValueError, match="canonical order"):
        _service().publish(
            evidence_class="walk_forward_backtest",
            observations=(second, first),
            panel_document={},
        )
    with pytest.raises(ValueError, match="must be unique"):
        _service().publish(
            evidence_class="walk_forward_backtest",
            observations=(first, first),
            panel_document={},
        )


def test_common_panel_rejects_unknown_evidence_class() -> None:
    with pytest.raises(ValueError, match="Unsupported Evidence Class"):
        _service().publish(
            evidence_class=cast(EvidenceClass, "historical"),
            observations=(PanelObservation(date(2026, 7, 29), "IWD"),),
            panel_document={},
        )
