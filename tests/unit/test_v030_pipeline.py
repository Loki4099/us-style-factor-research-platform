from datetime import date

import pandas as pd
import pytest

from style_rotation.data.ingestion.research import extend_market_history
from style_rotation.runtime.pipeline_worker import latest_due, research_selection, retry_delay


def rows(days, prices):
    return pd.DataFrame(
        [
            dict(
                listing_sid="asset",
                session_date=pd.Timestamp(d),
                close_as_traded=p,
                open_provider_split_normalized=p,
                high_provider_split_normalized=p,
                low_provider_split_normalized=p,
                close_provider_split_normalized=p,
                volume_provider_split_normalized=100,
                cash_dividend=0,
                capital_gain_distribution=0,
            )
            for d, p in zip(days, prices, strict=True)
        ]
    )


def test_research_refuses_hidden_session_gap(monkeypatch):
    old = rows(["2026-09-24"], [10])
    fresh = rows(["2026-09-24", "2026-09-28"], [10, 11])
    with pytest.raises(ValueError, match="session_gaps"):
        extend_market_history(
            old, fresh, date(2026, 9, 24), date(2026, 9, 28), [date(2026, 9, 25), date(2026, 9, 28)]
        )


def test_research_refuses_rewritten_raw_history():
    old = rows(["2026-09-24"], [10])
    fresh = rows(["2026-09-24", "2026-09-25"], [20, 21])
    with pytest.raises(ValueError, match="as_traded_prices_differ"):
        extend_market_history(old, fresh, date(2026, 9, 24), date(2026, 9, 25))


def test_research_append_preserves_prior_and_excludes_future(monkeypatch):
    monkeypatch.setattr(
        "style_rotation.data.ingestion.research.build_total_return_panel", lambda f: f
    )
    old = rows(["2026-09-24"], [10])
    fresh = rows(["2026-09-24", "2026-09-25", "2026-09-28"], [10, 11, 12])
    result = extend_market_history(
        old, fresh, date(2026, 9, 24), date(2026, 9, 25), [date(2026, 9, 25)]
    )
    assert list(result.close_as_traded) == [10, 11]
    pd.testing.assert_frame_equal(old, rows(["2026-09-24"], [10]))


def test_retry_is_bounded_and_nonzero():
    assert [retry_delay(n) for n in (1, 2, 3, 4, 5, 500)] == [60, 300, 900, 3600, 21600, 21600]


def test_due_uses_trading_calendar_and_branch_frequencies():
    assert latest_due("US", ["weekly"], date(2026, 9, 28)) == date(2026, 9, 25)
    assert latest_due("US", ["weekly", "daily"], date(2026, 9, 28)) == date(2026, 9, 28)
    assert latest_due("CN", ["monthly"], date(2026, 9, 28)) == date(2026, 8, 31)


def test_research_channel_mapping_is_copy_not_product_mutation():
    source = {
        "investment": {"activation_channel": "production_cn_etf_industry6"},
        "label": "production_cn_etf_industry6",
    }
    from style_rotation.product.execution_binding import migrate_configuration
    with pytest.raises(ValueError, match="explicitly_migrated"):
        research_selection(source)
    migrated = migrate_configuration(dict(framework_selection=source))["framework_selection"]
    result = research_selection(migrated)
    assert result["investment"]["activation_channel"] != "production_cn_etf_industry6"
    assert source["investment"]["activation_channel"] == "production_cn_etf_industry6"
    assert result["label"] == source["label"]


def test_recent_sina_appends_only_after_matching_overlap():
    import json

    from style_rotation.data.refresh.cn_sina import merge_recent_sina

    days = ["2026-09-22", "2026-09-23", "2026-09-24"]
    historical = pd.DataFrame(
        [
            {
                "session_date": pd.Timestamp(d),
                **{k + "_raw": 10 for k in ["open", "high", "low", "close", "volume"]},
            }
            for d in days
        ]
    )
    records = [
        {"day": d, **{k: "10" for k in ["open", "high", "low", "close", "volume"]}}
        for d in [*days, "2026-09-28"]
    ]
    payload = ("var _data=(" + json.dumps(records) + ");").encode()
    merged = merge_recent_sina(historical, payload)
    assert len(merged) == 4
    assert merged.session_date.max() == pd.Timestamp("2026-09-28")
    records[0]["volume"] = "100"
    with pytest.raises(ValueError, match="overlap_differs:volume"):
        merge_recent_sina(historical, ("var _data=(" + json.dumps(records) + ");").encode())


def test_recent_sina_never_executes_jsonp():
    from style_rotation.data.refresh.cn_sina import merge_recent_sina

    with pytest.raises(ValueError, match="envelope_invalid"):
        merge_recent_sina(pd.DataFrame(), b"alert(document.cookie)")


def test_refresh_rebase_ignores_only_storage_dtype():
    from importlib import import_module

    from style_rotation.runtime.continuous import ROOT

    assert ROOT.name == "MigratoryBird"
    changed = import_module("refresh_v024_production_asset_pool")._overlap_changed
    fields = [
        "open_provider_split_normalized",
        "high_provider_split_normalized",
        "low_provider_split_normalized",
        "close_provider_split_normalized",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
    ]
    parent = pd.DataFrame({key: [1.0, 2.0] for key in fields})
    update = parent.astype("int64")
    assert not changed(parent, update)
    update.loc[0, "cash_dividend"] = 2
    assert changed(parent, update)


def test_rolling_backtest_uses_latest_admitted_data_even_when_market_is_ahead(
    tmp_path, monkeypatch
):
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from style_rotation.runtime.pipeline_worker import PipelineWorker
    from tests.unit.test_v025_framework_inputs import draft as selection_fixture

    selection = selection_fixture()
    selection["investment"]["activation_channel"] = "research_us_stock_sp500_historical"
    compiled = SimpleNamespace(
        compiled_id=uuid4(),
        fingerprint="compiled-fixture",
        start=date(2007, 1, 2),
        end=date(2026, 6, 30),
    )
    sessions = Mock()
    sessions.compile.return_value = compiled
    sessions.submit.return_value = SimpleNamespace(task_id=uuid4(), status="completed")
    sessions.result.return_value = SimpleNamespace(paths=[])
    connection = Mock()
    engine = Mock()
    engine.begin.side_effect = lambda: nullcontext(connection)
    app = SimpleNamespace(
        state=SimpleNamespace(
            runtime_engine=engine, runtime_output=tmp_path, framework_sessions=sessions
        )
    )
    monkeypatch.setattr(
        "style_rotation.runtime.pipeline_worker.expected_session", lambda _: date(2026, 9, 28)
    )
    worker = PipelineWorker(app, "unused")
    binding = SimpleNamespace(
        product_key="fixture",
        product_version_id=uuid4(),
        configuration={"framework_selection": selection},
    )
    result = worker.backtest("task", binding, "fingerprint")
    assert result["end"] == date(2026, 6, 30)
    actual_draft = sessions.compile.call_args.args[0]
    assert actual_draft.start is None and actual_draft.end is None
    document = json.loads(next((tmp_path / "rolling-backtests").glob("*.json")).read_bytes())
    assert document["market_current"] is False
    assert document["expected_market_session"] == "2026-09-28"
    connection.execute.assert_called_once()
    sessions.release.assert_called_once()


def test_partial_asset_response_cannot_advance_research_coverage():
    history = rows(["2026-09-24"], [10])
    old = pd.concat([history, history.assign(listing_sid="missing-asset")], ignore_index=True)
    fresh = rows(["2026-09-24", "2026-09-25"], [10, 11])
    with pytest.raises(ValueError, match="research_asset_tail_missing:1"):
        extend_market_history(old, fresh, date(2026, 9, 24), date(2026, 9, 25))


@pytest.mark.parametrize("duplicate_history", [True, False])
def test_duplicate_rows_rejected_before_overlap_calculation(duplicate_history):
    old = rows(["2026-09-24"], [10])
    fresh = rows(["2026-09-24", "2026-09-25"], [10, 11])
    if duplicate_history:
        old = pd.concat([old, old], ignore_index=True)
    else:
        fresh = pd.concat([fresh, fresh.iloc[:1]], ignore_index=True)
    with pytest.raises(ValueError, match="research_duplicate_asset_session"):
        extend_market_history(old, fresh, date(2026, 9, 24), date(2026, 9, 25))


def test_unordered_provider_response_has_identical_research_output(monkeypatch):
    monkeypatch.setattr(
        "style_rotation.data.ingestion.research.build_total_return_panel", lambda f: f
    )
    old = rows(["2026-09-23", "2026-09-24"], [9, 10])
    fresh = rows(["2026-09-23", "2026-09-24", "2026-09-25"], [9, 10, 11])
    expected = extend_market_history(old, fresh, date(2026, 9, 24), date(2026, 9, 25))
    actual = extend_market_history(
        old.iloc[::-1], fresh.iloc[::-1], date(2026, 9, 24), date(2026, 9, 25)
    )
    pd.testing.assert_frame_equal(expected, actual)


def test_successful_acquisition_exit_cannot_hide_stale_publication(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.runtime.pipeline_worker import PipelineWorker

    app = SimpleNamespace(state=SimpleNamespace(runtime_engine=Mock(), runtime_output=tmp_path))
    worker = PipelineWorker(app, "unused")
    worker.pools = Mock()
    worker.pools.resolve.return_value = SimpleNamespace(
        coverage_end=date(2026, 9, 28), asset_pool_revision_id="old"
    )
    acquire = Mock(return_value=0)
    monkeypatch.setattr("style_rotation.runtime.pipeline_worker.refresh_lane", acquire)
    with pytest.raises(ValueError, match="without_current_publication"):
        worker.refresh("us_stock_sp500", date(2026, 9, 29))
    assert acquire.call_args.kwargs["target"] == date(2026, 9, 29)


def test_slow_backtest_does_not_block_next_acquisition_cycle(tmp_path):
    import threading
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.runtime.pipeline_worker import PipelineWorker

    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=Mock(), runtime_output=tmp_path)),
        "unused",
    )
    stopped = threading.Event()
    started = threading.Event()
    release = threading.Event()
    worker.stop = SimpleNamespace(
        is_set=stopped.is_set,
        set=stopped.set,
        wait=lambda seconds: stopped.wait(0.001 if seconds == 60 else seconds),
    )
    cycles = []

    def acquire(**options):
        cycles.append(options)
        if len(cycles) == 2:
            assert started.wait(2)
            assert not release.is_set()
            stopped.set()
            release.set()

    def slow(**options):
        started.set()
        assert release.wait(2)

    worker.cycle = acquire
    worker.run_recommendations = Mock()
    worker.run_backtests = slow
    try:
        worker._continuous_cycles({"lanes": ["us_stock_sp500"]})
    finally:
        release.set()
        stopped.set()
    assert len(cycles) == 2
    assert all(not c["backtests"] for c in cycles)


def test_stale_research_does_not_hold_back_production_acquisition(tmp_path, monkeypatch):
    monkeypatch.setattr("style_rotation.data.security_distribution.maintain_distributions", lambda *a: {})
    monkeypatch.setattr("style_rotation.runtime.maintenance_receipt.input_token", lambda *a: "facts")
    monkeypatch.setattr("style_rotation.runtime.maintenance_receipt.publication_state", lambda *a: {"state":"ready","fence":1})
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.runtime.pipeline_worker import PipelineWorker

    connection = Mock()
    connection.execute.return_value = []
    engine = Mock()
    engine.connect.return_value = nullcontext(connection)
    products = Mock()
    products.list.return_value = []
    app = SimpleNamespace(
        state=SimpleNamespace(
            runtime_engine=engine,
            runtime_output=tmp_path,
            product_management=products,
            product_recommendations=Mock(),
        )
    )
    worker = PipelineWorker(app, "unused")
    worker.pools = Mock()
    worker.pools.resolve.side_effect = lambda **kw: SimpleNamespace(
        coverage_end=date(2026, 6, 30)
        if kw["profile"] == "research_backtest"
        else date(2026, 9, 28),
        asset_pool_revision_id="production",
        asset_states=(),
    )
    worker.task = Mock()
    monkeypatch.setattr(
        "style_rotation.runtime.pipeline_worker.expected_session", lambda _: date(2026, 9, 29)
    )
    from datetime import UTC, datetime

    fixed = datetime(2026, 10, 2, 1, tzinfo=UTC)
    monkeypatch.setattr(
        "style_rotation.runtime.pipeline_worker.datetime", SimpleNamespace(now=lambda *args: fixed)
    )
    worker.prepare_lane = Mock()
    connection.scalar.return_value = True
    monkeypatch.setattr("style_rotation.data.publication_readiness.publication", lambda *a: nullcontext({}))
    monkeypatch.setattr("style_rotation.product.run_revision.candidate_inputs", lambda *a,**kw: {})
    worker.shared_inputs_current=Mock(return_value=True)
    worker.cycle(lanes=["us_stock_sp500"], backtests=False)
    calls = [
        call
        for call in worker.task.call_args_list
        if call.args[:2] == ("refresh", "us_stock_sp500")
    ]
    assert len(calls) == 1
    from style_rotation.runtime.pipeline_worker import acquisition_fingerprint

    assert calls[0].args[2] == acquisition_fingerprint(
        "us_stock_sp500", date(2026, 9, 29), recheck_at=fixed
    )


def test_fixed_pool_append_scopes_shared_files_without_dropping_declared_assets():
    from style_rotation.data.ingestion.research import fixed_market_inputs

    history = pd.DataFrame({"listing_sid": ["selected", "other_pool"]})
    recent = pd.DataFrame({"listing_sid": ["selected", "another_pool"]})
    left, right = fixed_market_inputs(history, recent, {"selected"})
    assert left.listing_sid.tolist() == right.listing_sid.tolist() == ["selected"]
    assert len(history) == 2
    for selected in ({"selected", "missing"}, {"other_pool"}, set()):
        with pytest.raises(ValueError, match="research_fixed_market_scope_"):
            fixed_market_inputs(history, recent, selected)


def test_slow_recommendations_do_not_block_acquisition_or_queue_duplicates(tmp_path):
    import threading
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.runtime.pipeline_worker import PipelineWorker

    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=Mock(), runtime_output=tmp_path)),
        "unused",
    )
    stopped, started, release = threading.Event(), threading.Event(), threading.Event()
    worker.stop = SimpleNamespace(
        is_set=stopped.is_set, set=stopped.set, wait=lambda _: stopped.wait(0.01)
    )
    cycles, batches = [], []

    def acquire(**options):
        cycles.append(options)
        if len(cycles) == 3:
            assert started.wait(2)
            assert not release.is_set()
            stopped.set()
            release.set()

    def slow(**options):
        batches.append(options)
        started.set()
        assert release.wait(3)

    worker.cycle, worker.run_recommendations = acquire, slow
    worker.run_backtests = Mock()
    worker.run_membership = Mock()
    try:
        worker._continuous_cycles({"backtests": False})
    finally:
        release.set()
        stopped.set()
    assert len(cycles) == 3 and len(batches) == 1
    assert all(not c["recommendations"] and not c["backtests"] for c in cycles)
    worker.run_backtests.assert_not_called()


def test_vix_task_revalidates_binding_after_stock_release_replaces_pool(tmp_path, monkeypatch):
    monkeypatch.setattr("style_rotation.data.security_distribution.maintain_distributions", lambda *a: {})
    monkeypatch.setattr("style_rotation.runtime.maintenance_receipt.input_token", lambda *a: "facts")
    monkeypatch.setattr("style_rotation.runtime.maintenance_receipt.publication_state", lambda *a: {"state":"ready","fence":1})
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.runtime.pipeline_worker import PipelineWorker

    target = date(2026, 9, 30)
    pool = Mock(coverage_end=target, asset_pool_revision_id="replacement", asset_states=())
    pool.binding.side_effect = LookupError("missing reference after stock publication")
    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=Mock(), runtime_output=tmp_path)),
        "unused",
    )
    worker.pools = Mock(resolve=Mock(return_value=pool))
    worker.task = Mock()
    monkeypatch.setattr("style_rotation.runtime.pipeline_worker.expected_session", lambda _: target)
    worker.prepare_lane = Mock()
    worker.engine.connect = Mock(
        return_value=__import__("contextlib").nullcontext(Mock(scalar=Mock(return_value=True)))
    )
    monkeypatch.setattr("style_rotation.data.publication_readiness.publication", lambda *a: __import__("contextlib").nullcontext({}))
    monkeypatch.setattr("style_rotation.product.run_revision.candidate_inputs", lambda *a,**kw: {})
    worker.shared_inputs_current=Mock(return_value=True)
    worker.cycle(lanes=["us_stock_sp500"], recommendations=False, backtests=False)
    call = next(c for c in worker.task.call_args_list if c.args[:2] == ("refresh", "vix"))
    validate = call.kwargs["completed_is_valid"]
    assert not validate()
    pool.binding.side_effect = None
    pool.binding.return_value = SimpleNamespace(coverage_end=date(2026, 9, 29))
    assert not validate()
    pool.binding.return_value = SimpleNamespace(coverage_end=target)
    assert validate()


def test_current_prices_complete_acquisition_independently_of_member_observation(tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.data.production import PRODUCTION_LANES
    from style_rotation.runtime.pipeline_worker import PipelineWorker

    target = date(2026, 9, 30)
    connection = Mock()
    connection.scalar.return_value = date(2026, 9, 28)
    engine = SimpleNamespace(connect=lambda: nullcontext(connection))
    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=engine, runtime_output=tmp_path)),
        "unused",
    )
    worker.pools = Mock(
        resolve=Mock(
            return_value=SimpleNamespace(coverage_end=target, membership_revision_id="observed")
        )
    )
    assert worker.acquisition_is_current(PRODUCTION_LANES["us_stock_sp500"], target)
    connection.scalar.assert_not_called()
    worker.pools.resolve.return_value.coverage_end = date(2026, 9, 29)
    assert not worker.acquisition_is_current(PRODUCTION_LANES["us_stock_sp500"], target)


def test_member_parser_change_changes_acquisition_identity_without_resetting_retries(monkeypatch):
    from style_rotation.data import current_membership
    from style_rotation.runtime.pipeline_worker import acquisition_fingerprint

    day = date(2026, 9, 30)
    before = acquisition_fingerprint("us_stock_sp500", day)
    assert before == acquisition_fingerprint("us_stock_sp500", day)
    monkeypatch.setattr(current_membership, "CURRENT_MEMBERSHIP_PARSER_POLICY", "next-policy")
    assert before != acquisition_fingerprint("us_stock_sp500", day)
    assert acquisition_fingerprint("cn_etf_industry6", day) == str(day)


def test_acquisition_recheck_is_bounded_and_survives_same_target_day():
    from datetime import UTC, datetime, timedelta

    from style_rotation.runtime.pipeline_worker import acquisition_fingerprint

    now = datetime(2026, 10, 2, 1, tzinfo=UTC)
    day = date(2026, 10, 1)
    first = acquisition_fingerprint("cn_etf_industry6", day, recheck_at=now)
    assert first == acquisition_fingerprint(
        "cn_etf_industry6", day, recheck_at=now + timedelta(hours=1)
    )
    assert first != acquisition_fingerprint(
        "cn_etf_industry6", day, recheck_at=now + timedelta(hours=6)
    )


def test_complete_reference_rebinding_refuses_shorter_history_and_keeps_prices_separate():
    from types import SimpleNamespace

    from style_rotation.data.ingestion.compatibility_references import reference_replacements

    def binding(role, revision, first, last):
        return SimpleNamespace(
            dataset_role=role, dataset_revision_id=revision, coverage_start=first, coverage_end=last
        )

    old = SimpleNamespace(
        bindings=(
            binding("calendar", 1, 1, 10),
            binding("valuation_market", 2, 1, 10),
            binding("treasury_3mo", 3, 1, 10),
        )
    )
    new = SimpleNamespace(
        bindings=(
            binding("calendar", 4, 1, 10),
            binding("valuation_market", 5, 1, 11),
            binding("treasury_3mo", 6, 9, 11),
        )
    )
    assert set(reference_replacements(old, new)) == {"calendar"}


def test_source_recheck_preserves_head_only_when_full_canonical_frame_matches():
    import sys
    from importlib import import_module
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    same = import_module("refresh_v024_production_asset_pool")._same_market_facts
    prior = rows(["2026-09-24", "2026-09-25"], [10, 11]).set_index(["listing_sid", "session_date"])
    assert same(prior, prior.iloc[::-1].copy())
    changed = prior.copy()
    changed.loc[changed.index[-1], "close_as_traded"] = 12
    assert not same(prior, changed)
    assert not same(prior, prior.iloc[:1])
    assert not same(None, prior)


def test_source_recheck_ignores_observation_metadata_but_not_market_facts():
    import sys
    from importlib import import_module
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    same = import_module("refresh_v024_production_asset_pool")._same_market_facts
    prior = rows(["2026-09-24", "2026-09-25"], [10, 11]).set_index(["listing_sid", "session_date"])
    prior["source_as_of_at"] = pd.Timestamp("2026-10-01", tz="UTC")
    prior["source_row_fingerprint"] = "old"
    fresh = prior.assign(
        source_as_of_at=pd.Timestamp("2026-10-02", tz="UTC"), source_row_fingerprint="new"
    )
    assert same(prior, fresh)
    for field in ("close_as_traded", "volume_provider_split_normalized", "cash_dividend"):
        revised = fresh.copy()
        revised.loc[revised.index[-1], field] += 1
        assert not same(prior, revised), field
    assert not same(prior, fresh.iloc[:1])


@pytest.mark.parametrize("change", [None, "date", "member", "policy"])
def test_member_recheck_distinguishes_observation_provenance_from_membership(change):
    import sys
    from contextlib import nullcontext
    from importlib import import_module
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    module = import_module("refresh_v024_production_asset_pool")
    header = dict(
        universe_definition_id="pool",
        coverage_start=date(2026, 9, 30),
        coverage_end=date(2026, 9, 30),
        disclosure_document={"parser_policy": module.CURRENT_MEMBERSHIP_PARSER_POLICY},
    )
    updated = dict(header)
    if change == "date":
        updated["coverage_end"] = date(2026, 10, 1)
    if change == "policy":
        updated["disclosure_document"] = {"parser_policy": "old"}
    members = [("asset", date(2026, 9, 30), None)]
    other = [("other", date(2026, 9, 30), None)] if change == "member" else members
    results = [Mock(), Mock(), Mock(), Mock()]
    results[0].mappings.return_value.one.return_value = header
    results[1].all.return_value = members
    results[2].mappings.return_value.one.return_value = updated
    results[3].all.return_value = other
    connection = Mock()
    connection.execute.side_effect = results
    engine = SimpleNamespace(connect=lambda: nullcontext(connection))
    assert module._same_membership_facts(engine, "old-observation", "new-observation") == (
        change is None
    )
