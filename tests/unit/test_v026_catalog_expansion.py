from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from style_rotation.data.providers.cboe import VIX_HISTORY_URL, CboeVixDailyProvider
from style_rotation.data.references import parse_cboe_vix_payload
from style_rotation.data.refresh.planning import ProviderFetchRequest
from style_rotation.factor.catalog_details import factor_catalog_detail
from style_rotation.factor.catalog_queries import search_catalog
from style_rotation.factor.library_contracts import FactorRegistry

ROOT = Path(__file__).resolve().parents[2]


def parse(text):
    return parse_cboe_vix_payload(
        text.encode(),
        start=date(2026, 3, 6),
        end=date(2026, 3, 9),
        source_as_of_at=datetime(2026, 3, 11, tzinfo=UTC),
    ).reset_index()


def test_vix_parser_preserves_units_source_time_and_dst_safe_availability():
    frame = parse("DATE,OPEN,HIGH,LOW,CLOSE\n03/06/2026,20,23,19,22\n03/09/2026,21,24,20,23\n")
    assert frame.close_reference.tolist() == [22, 23]
    assert frame.known_at.tolist() == [
        pd.Timestamp("2026-03-07T05:00:00Z"),
        pd.Timestamp("2026-03-10T04:00:00Z"),
    ]
    assert frame.volume_reference.isna().all()
    assert frame.source_as_of_at.nunique() == 1
    assert (frame.source_as_of_at > frame.known_at).all()


@pytest.mark.parametrize(
    "rows,reason",
    [
        ("03/06/2026,20,23,19,22\n03/06/2026,20,23,19,22", "duplicate_or_unsorted"),
        ("03/09/2026,20,23,19,22\n03/06/2026,20,23,19,22", "duplicate_or_unsorted"),
        ("03/06/2026,20,23,19,NaN", "finite_positive"),
        ("03/06/2026,20,23,19,-1", "finite_positive"),
        ("03/06/2026,20,23,19,100", "ohlc_inconsistent"),
    ],
)
def test_vix_parser_fails_closed_without_repair_or_filling(rows, reason):
    with pytest.raises(ValueError, match=reason):
        parse("DATE,OPEN,HIGH,LOW,CLOSE\n" + rows + "\n")


def test_vix_parser_keeps_missing_dates_absent_and_rejects_unavailable_close():
    text = "DATE,OPEN,HIGH,LOW,CLOSE\n03/06/2026,20,23,19,22\n03/09/2026,21,24,20,23\n"
    assert len(parse(text)) == 2
    with pytest.raises(ValueError, match="unavailable_sessions"):
        parse_cboe_vix_payload(
            text.encode(),
            start=date(2026, 3, 6),
            end=date(2026, 3, 9),
            source_as_of_at=datetime(2026, 3, 9, 21, tzinfo=UTC),
        )


def test_all_catalog_details_derive_formula_warmup_and_provenance_from_registry():
    registry = FactorRegistry.model_validate_json(
        (ROOT / "v0.26/contracts/registries/factors.v0.26.0.json").read_text(encoding="utf-8")
    )
    definitions = {d.definition_id: d for d in registry.definitions}
    for entry in registry.catalog.entries:
        detail = factor_catalog_detail(registry, entry.factor_id)
        assert detail.formula == definitions[entry.formula_definition_id].source_formula
        assert detail.input_history_sessions >= detail.required_history_sessions
        assert detail.notes and detail.dependency_roles
        if entry.collection == "qlib_alpha158":
            assert any("157" in n.zh and "157" in n.en for n in detail.notes)
    vix = factor_catalog_detail(registry, "context.VIX_LOG_LEVEL")
    assert vix.entry.scope == "market_technical"
    assert any("percentage points" in note.en for note in vix.notes)
    for query in ("VIX", "隐含波动率", "恐慌指数", "implied volatility"):
        assert "context.VIX_LOG_LEVEL" in {
            e.factor_id for e in search_catalog(registry.catalog, query)
        }


def test_old_vix_gap_discloses_unit_mismatch_without_rewriting_formula():
    registry = FactorRegistry.model_validate_json(
        (ROOT / "v0.26/contracts/registries/factors.v0.26.0.json").read_text(encoding="utf-8")
    )
    detail = factor_catalog_detail(registry, "context.VIX_RV21_VARIANCE_GAP")
    assert any("单位及期限不一致" in n.zh for n in detail.notes)
    assert detail.formula == "Mean(vix.close_reference,21)^2-Sum(SPY close_adj logret^2,21)"


def test_cboe_provider_preserves_exact_payload_and_rejects_other_symbols(monkeypatch):
    from style_rotation.data.providers import cboe

    payload = b"DATE,OPEN,HIGH,LOW,CLOSE\n03/06/2026,20,23,19,22\n"

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return payload

    def fetch(request, timeout):
        assert request.full_url == VIX_HISTORY_URL and timeout == 30
        return Response()

    monkeypatch.setattr(cboe, "urlopen", fetch)
    request = ProviderFetchRequest(
        subject_key="vix",
        provider_symbol="VIX",
        start=date(2026, 3, 6),
        end_exclusive=date(2026, 3, 10),
        request_fingerprint="a" * 64,
    )
    result = CboeVixDailyProvider().fetch(request)
    assert result.payload == payload
    assert result.response_metadata["payload_scope"] == "full_history"
    with pytest.raises(ValueError, match="only_supports_vix"):
        CboeVixDailyProvider().fetch(request.model_copy(update={"provider_symbol": "SPX"}))
