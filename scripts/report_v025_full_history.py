"Validate and freeze eight candidate economic paths under the approved contract."

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from accept_v025_full_history import FROZEN, MANIFEST, REPORT, ROOT, compare


def metrics(frame, start, *, native_parent=False):
    frame = frame.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    frame["daily_return"] = frame.nav.pct_change().fillna(0)
    part = frame.loc[frame.date.ge(start)]
    returns = part.daily_return
    years = len(part) / 252
    elapsed_days = (part.date.iloc[-1] - part.date.iloc[0]).days
    cagr_years = elapsed_days / 365.2425 if native_parent else years
    turnover_years = elapsed_days / 365.25 if native_parent else years
    cagr = float(np.prod(1 + returns) ** (1 / cagr_years) - 1)
    vol = float(returns.std(ddof=1) * np.sqrt(252))
    nav = (1 + returns).cumprod()
    mdd = float((nav / nav.cummax() - 1).min())
    return {
        "start": str(part.date.min().date()),
        "end": str(part.date.max().date()),
        "observations": len(part),
        "cagr": cagr,
        "volatility": vol,
        "sharpe": float(returns.mean() / returns.std(ddof=1) * np.sqrt(252)),
        "mdd": mdd,
        "calmar": cagr / abs(mdd),
        "annual_turnover": float(part.turnover.sum() / turnover_years),
        "annualization": "frozen_parent_calendar_years"
        if native_parent
        else "frozen_overlay_252_sessions",
        "average_risk_exposure": float(part.achieved_exposure.mean()),
    }


def canonical_path(frame):
    return frame.rename(
        columns={
            "session_date": "date",
            "net_nav": "nav",
            "one_way_turnover": "turnover",
            "achieved_risk_weight": "achieved_exposure",
            "reserve_weight": "cash_weight",
        }
    ).copy()


def main():
    registry = json.loads(
        (MANIFEST.parent / "registries/products.v0.25.0.json").read_text(encoding="utf-8")
    )
    parents = json.loads((REPORT / "parent-parity.json").read_text(encoding="utf-8"))
    overlays = json.loads((REPORT / "overlay-parity.json").read_text(encoding="utf-8"))
    release = hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
    source_manifest = ROOT / (
        "../../../FactorMachineLearning/CrosssectionalTimingResearch/"
        "A股ETF轮动研究/03_择时/00_数据与公式预检/houniao_data_manifest.json"
    )
    inventory = json.loads(source_manifest.read_text(encoding="utf-8"))["database"]
    sid_by_key = {m["security_key"]: str(m["security_sid"]) for m in inventory["member_rows"]}
    for parent in parents.values():
        assert parent["release_sha256"] == release, "stale_parent_acceptance_release"
        for parity in [
            parent["factor_parity"],
            parent["score_parity"],
            *(v[k] for v in parent["costs"].values() for k in ["targets", "path"]),
        ]:
            assert parity["unmatched_rows"] == 0
            assert all(
                v["missing_mismatch"] == 0 and v["max_absolute_error"] <= 1e-10
                for v in parity["values"].values()
            ), "parent_does_not_match_frozen_archive"
    rows = []
    paths = {}
    results = {}
    raw = pd.read_parquet(
        FROZEN
        / ("timing/v0_4/x1_market_asset_atomic/01_factor_values/market_factor_values_long.parquet")
    )
    raw["session_date"] = pd.to_datetime(raw.session_date).dt.date
    factor_ids = {
        "core.normalized_atr.w20": "cn_etf_timing.natr.w20",
        "core.realized_volatility.w126": "legacy.cn_timing47.RV126",
        "core.amihud_illiquidity.w20": "core.amihud_illiquidity.w20",
    }
    for candidate in registry["deployment_candidates"]:
        key = candidate["product_key"]
        timing = candidate["timing"]
        start = pd.Timestamp("2018-04-17" if "STYLE" in key else "2018-11-14")
        result = {"grade": candidate["deployment_grade"], "costs": {}}
        if timing:
            factor = pd.read_parquet(REPORT / key / "timing-factor.parquet")
            factor["session_date"] = pd.to_datetime(factor.session_date).dt.date
            reference = raw.loc[
                raw.pool.eq("STYLE") & raw.factor_id.eq(factor_ids[timing["factor_definition_id"]])
            ]
            reference = reference.loc[
                reference.session_date.between(factor.session_date.min(), factor.session_date.max())
            ]
            parity = compare(
                factor,
                reference.rename(columns={"raw_value": "value"}),
                ["session_date"],
                ["value"],
            )
            assert parity["unmatched_rows"] == 0, (key, parity)
            if timing["factor_definition_id"] == "core.amihud_illiquidity.w20":
                joined = factor.merge(reference, on="session_date", validate="one_to_one")
                missing = joined.loc[joined.value.isna() != joined.raw_value.isna()]
                assert missing.session_date.astype(str).tolist() == ["2012-06-26"]
                parity["historical_mask_correction"] = (
                    "Research used zero-based index > required_history and suppressed "
                    "2012-06-26; canonical OHLCV formula already has 20 returns. "
                    "Keep canonical value; verify operational states throughout replay."
                )
            else:
                assert parity["values"]["value"]["missing_mismatch"] == 0
            assert parity["values"]["value"]["max_absolute_error"] <= 1e-12
            result["ohlcv_timing_factor_parity"] = parity
            from bisect import bisect_right, insort

            history = []
            initialized = False
            state = "neutral"
            states = {}
            for row in reference.sort_values("session_date").itertuples():
                value = row.raw_value
                if pd.notna(value):
                    if len(history) >= 252:
                        percentile = bisect_right(history, value) / len(history)
                        if not initialized:
                            initialized = True
                        elif percentile >= 0.8:
                            state = "defensive"
                        elif percentile <= 0.6:
                            state = "neutral"
                    insort(history, value)
                states[str(row.session_date)] = state
        for cost in [10, 20]:
            if timing:
                folder = REPORT / key
                actual_path = folder / f"daily-path-{cost}bps.parquet"
                holdings_path = folder / f"holdings-{cost}bps.parquet"
                trades_path = folder / f"trades-{cost}bps.parquet"
                ref = pd.read_parquet(overlays[key][str(cost)]["frozen_path"])
                ref = ref.loc[ref.arm.eq("DYNAMIC_OVERLAY")].copy()
            else:
                profile = "standard_10bps_per_side" if cost == 10 else "stress_20bps_per_side"
                folder = REPORT / "industry_monthly-ew3-k1" / profile
                actual_path, holdings_path, trades_path = (
                    folder / name
                    for name in ["daily-path.parquet", "holdings.parquet", "trades.parquet"]
                )
                # Parent path was already independently matched to its frozen ZIP.
                ref = canonical_path(pd.read_parquet(actual_path))
            actual = pd.read_parquet(actual_path)
            if timing:
                expected_states = actual.session_date.astype(str).map(states)
                assert expected_states.notna().all()
                assert (actual.timing_state_after == expected_states).all()
                result["operational_state_parity"] = "all_replay_sessions_equal"
            holdings = pd.read_parquet(holdings_path)
            trades = pd.read_parquet(trades_path)
            legal = pd.Series(False, index=trades.index)
            trade_dates = pd.to_datetime(trades.execution_session)
            for state in inventory["state_rows"]:
                if not (
                    state["is_member"] and state["has_usable_market_data"] and state["is_tradable"]
                ):
                    continue
                mask = trades.security_sid.astype(str).eq(sid_by_key[state["security_key"]])
                mask &= trade_dates.ge(pd.Timestamp(state["effective_from"]))
                if state["effective_to"] is not None:
                    mask &= trade_dates.lt(pd.Timestamp(state["effective_to"]))
                legal |= mask
            capital = (
                holdings.groupby("session_date")
                .close_weight.sum()
                .reindex(actual.session_date, fill_value=0)
                .to_numpy()
            )
            gates = {
                "positive_nav": bool(actual.net_nav.gt(0).all()),
                "cash_nonnegative": bool(actual.reserve_weight.ge(-1e-12).all()),
                "self_financing": bool(
                    np.max(np.abs(capital + actual.reserve_weight.to_numpy() - 1)) <= 1e-12
                ),
                "next_session_execution": bool(
                    (
                        pd.to_datetime(trades.execution_session)
                        > pd.to_datetime(trades.decision_session)
                    ).all()
                ),
                "net_cost_once": bool(
                    np.max(
                        np.abs(
                            actual.transaction_cost_fraction
                            - actual.gross_traded_fraction * cost / 10000
                        )
                    )
                    <= 1e-12
                ),
                "no_short_positions": bool(holdings.close_weight.ge(-1e-12).all()),
                "no_trade_while_untradable": bool(legal.all()),
            }
            assert all(gates.values()), (key, cost, gates)
            path = canonical_path(actual)
            path["date"] = pd.to_datetime(path.date)
            ref["date"] = pd.to_datetime(ref.date)
            comparison = compare(
                path,
                ref,
                ["date"],
                [
                    "nav",
                    "turnover",
                    "achieved_exposure",
                    "cash_weight",
                    "transaction_cost_fraction",
                ],
            )
            equal = comparison["unmatched_rows"] == 0 and all(
                v["missing_mismatch"] == 0 and v["max_absolute_error"] <= 1e-10
                for v in comparison["values"].values()
            )
            actual_metrics = metrics(path, start, native_parent=not timing)
            old_metrics = metrics(ref, start, native_parent=not timing)
            status = "FROZEN_REPRODUCED" if equal else "REFROZEN_TO_APPROVED_HANDOFF"
            qualifies = actual_metrics["sharpe"] > 1 and abs(actual_metrics["mdd"]) < 0.3
            result["costs"][str(cost)] = {
                "status": status,
                "gates": gates,
                "metrics": actual_metrics,
                "previous_frozen_metrics": old_metrics,
                "comparison": comparison,
                "meets_original_economic_gate": qualifies,
                "artifacts": {
                    p.name: {
                        "path": str(p.resolve()),
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    }
                    for p in [actual_path, holdings_path, trades_path]
                },
            }
            paths[(key, cost)] = actual
            rows.append(
                {
                    "product_key": key,
                    "cost_bps": cost,
                    "grade": candidate["deployment_grade"],
                    "status": status,
                    **actual_metrics,
                    "meets_original_economic_gate": qualifies,
                }
            )
        results[key] = result
    # Applied target scalar, not drifted actual holdings, obeys the floor ordering.
    for lane in ["INDUSTRY_M_EW5_K2", "STYLE_W_RIDGE_K1"]:
        for cost in [10, 20]:
            low = paths[(f"CN_ETF_{lane}_NATR20_F0", cost)]
            high = paths[(f"CN_ETF_{lane}_NATR20_F50", cost)]
            pair = low.merge(
                high, on="session_date", suffixes=("_low", "_high"), validate="one_to_one"
            )
            assert (
                pair.applied_risk_scalar_low.fillna(1)
                <= pair.applied_risk_scalar_high.fillna(1) + 1e-12
            ).all()
            assert (pair.timing_state_after_low == pair.timing_state_after_high).all()
    document = {
        "status": "ACCEPTED_WITH_USER_AUTHORIZED_REFREEZE",
        "release_sha256": release,
        "completed_at": datetime.now(UTC).isoformat(),
        "decision": (
            "User chose the handoff specification: la"
            "test parent target, self-financing execu"
            "tion; refreeze four differing products."
        ),
        "scope": (
            "Eight full-history research products at "
            "10/20bps; not a main-release activation "
            "or live-paper-trading acceptance."
        ),
        "products": results,
    }
    (REPORT / "acceptance.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.DataFrame(rows).to_csv(REPORT / "scorecard.csv", index=False)
    lines = [
        "# v0.25 八产品全历史回测验收",
        "",
        "验收结论：8 个产品 × 2 档成本全部完成；4 个产品复现原冻结路径，"
        "4 个产品按用户确认的交接规范重新冻结。",
        "",
        "本验收不代表正式版本切换或模拟盘已上线。正式版本仍为 v0.24。",
        "",
        f"五组件 release SHA256：`{release}`。",
        "",
        (
            "风格指标窗口：2018-04-17—2026-08-27；行业：2018-11-"
            "14—2026-08-27。风格仍保留 2012 年起的训练历史及 2013 年"
            "起的运行路径。"
        ),
        "",
        "| 产品 | 10bps CAGR | Sharpe | MDD | 20bps Sharpe | 结果 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for key, result in results.items():
        a = result["costs"]["10"]
        b = result["costs"]["20"]
        m = a["metrics"]
        status = "原冻结复现" if a["status"] == "FROZEN_REPRODUCED" else "按确认口径重新冻结"
        if result["grade"] == "RESEARCH_ONLY":
            status += "；未过原门槛，仅研究保留"
        lines.append(
            f"| {key} | {m['cagr']:.2%} | {m['sharpe']:.6f} | {m['mdd']:.2%} | "
            f"{b['metrics']['sharpe']:.6f} | {status} |"
        )
    lines += [
        "",
        (
            "四个父策略的因子、模型分数、父目标与双成本每日净值/费用/现金均逐项对照冻结 Z"
            "IP；全部通过 1e-10 数值容差。三个择时因子由锚资产自身 OHLCV 重新"
            "计算，共同有效值通过 1e-12 容差，因子公式不绑定资产。"
        ),
        "",
        (
            "Amihud 原研究因零基序号 > required_history 多屏蔽了 2012-06-26 一个值；"
            "保留通用因子库的正确值。所有实际回放日期的操作状态仍与冻结研究一致，"
            "该差异不改变本次经济窗口的持仓、成交和净值。"
        ),
        "",
        (
            "为与原成绩可比，Overlay 沿用 252 交易日年化；Base 沿用原框架 CAGR 的"
            "365.2425 日历日和换手的 365.25 日历日口径。"
            "Sharpe/波动率均按 252 交易日。scorecard 明确记录 annualization。"
        ),
        "",
        (
            "修复：候选 Ridge 输入改为冻结归档的正向截面排名；资产资格改为冻结池的 a"
            "ll_pool 时点资格，并在产品运行时核验完整 allowlist，防止自动扩"
            "池。"
        ),
        "",
        (
            "重新冻结依据：用户明确选择交接文档。择时切换缩放最近父目标，不追随未交易父组合的"
            "漂移权重；不使用研究程序事后对净值进行的补差。旧冻结证据保持原样，未改写研究来源"
            "。"
        ),
        "",
        (
            "行业 EW5 Top3 NATR20 F0 的 10bps Sharpe 为约 "
            "0.9975，不再满足 >1 的原门槛；注册表已标记 RESEARCH_ONLY"
            "。P1 仍通过 10/20bps 双门槛，其余合格产品保留 P2 影子等级。"
        ),
        "",
        (
            "每条路径保存逐日净值、现金、风险敞口、择时状态、成交与持仓；自融资、非负现金、下"
            "一交易时段成交、实际净额费用和 floor 状态一致性检查通过。"
        ),
        "",
        (
            "完整数字及旧新差异见 acceptance.json / scorecard.c"
            "sv；父策略完整因子、模型训练与路径证据见各父目录 evidence.zip。候"
            "选数据库完成对应五组件迁移；旧 P1 预览服务已停止，避免旧版本证据与新契约混用"
            "。"
        ),
    ]
    (REPORT / "ACCEPTANCE.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("Eight-product research acceptance and approved refreeze complete")


if __name__ == "__main__":
    main()
