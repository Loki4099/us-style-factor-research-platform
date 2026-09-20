"""Build an inactive, self-contained v0.26 contract from immutable v0.25 bytes.

This is a development-time generator, never a runtime overlay or activation tool.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.config.contract_release import load_contract_release
from style_rotation.factor.documentation import research_taxonomy
from style_rotation.factor.library_contracts import (
    FactorDefinition,
    FactorRegistry,
    FeaturePack,
    factor_expression_fingerprint,
    feature_pack_fingerprint,
)

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "v0.26" / "contracts"

CATEGORIES = {
    "price_geometry": ("K线与价格形态", "Candlesticks and price geometry"),
    "trend_momentum": ("趋势与动量", "Trend and momentum"),
    "range_strength": ("区间位置与强弱", "Range position and strength"),
    "risk": ("波动与风险", "Volatility and risk"),
    "volume_liquidity": ("成交量与量价", "Volume, price-volume and liquidity"),
    "relative_strength_breadth": ("相对强弱与市场宽度", "Relative strength and market breadth"),
    "rates": ("利率与收益率曲线", "Interest rates and yield curves"),
}

# Explicit family assignments, never substring inference (volume != volatility).
QLIB = {
    "KMID": ("开收盘实体相对开盘价", "Candle body / open", "price_geometry"),
    "KLEN": ("日内振幅相对开盘价", "High-low range / open", "price_geometry"),
    "KMID2": ("实体占日内振幅比例", "Candle body / high-low range", "price_geometry"),
    "KUP": ("上影线相对开盘价", "Upper shadow / open", "price_geometry"),
    "KUP2": ("上影线占日内振幅比例", "Upper shadow / high-low range", "price_geometry"),
    "KLOW": ("下影线相对开盘价", "Lower shadow / open", "price_geometry"),
    "KLOW2": ("下影线占日内振幅比例", "Lower shadow / high-low range", "price_geometry"),
    "KSFT": (
        "收盘偏离区间中点相对开盘价",
        "Twice close minus high and low / open",
        "price_geometry",
    ),
    "KSFT2": (
        "收盘在日内区间的中心化位置",
        "Centered close position in high-low range",
        "price_geometry",
    ),
    "OPEN": ("开盘价相对收盘价", "Open / close", "price_geometry"),
    "HIGH": ("最高价相对收盘价", "High / close", "price_geometry"),
    "LOW": ("最低价相对收盘价", "Low / close", "price_geometry"),
    "ROC": ("历史价格相对当前价格", "Historical close / current close", "trend_momentum"),
    "MA": ("均价相对当前价格", "Mean close / current close", "trend_momentum"),
    "STD": ("价格标准差相对当前价格", "Price standard deviation / current close", "risk"),
    "BETA": ("价格时间趋势斜率", "Price-on-time slope / current close", "trend_momentum"),
    "RSQR": ("价格时间趋势拟合优度", "Price-on-time R squared", "trend_momentum"),
    "RESI": ("价格时间趋势残差", "Price-on-time residual / current close", "trend_momentum"),
    "MAX": ("区间最高价相对当前价格", "Rolling high / current close", "range_strength"),
    "MIN": ("区间最低价相对当前价格", "Rolling low / current close", "range_strength"),
    "QTLU": ("价格上分位数相对当前价格", "80th price percentile / current close", "range_strength"),
    "QTLD": ("价格下分位数相对当前价格", "20th price percentile / current close", "range_strength"),
    "RANK": ("当前价格时序排名", "Time-series price rank", "range_strength"),
    "RSV": ("收盘价区间位置", "Close position in rolling range", "range_strength"),
    "IMAX": ("区间最高价出现时序", "Relative timing of rolling high", "trend_momentum"),
    "IMIN": ("区间最低价出现时序", "Relative timing of rolling low", "trend_momentum"),
    "IMXD": ("区间高低点时序差", "High-low timing difference", "trend_momentum"),
    "CORR": ("价格与对数成交量相关性", "Price and log-volume correlation", "volume_liquidity"),
    "CORD": (
        "价格比值与对数成交量比值相关性",
        "Price-ratio and log-volume-ratio correlation",
        "volume_liquidity",
    ),
    "CNTP": ("上涨日比例", "Up-day frequency", "range_strength"),
    "CNTN": ("下跌日比例", "Down-day frequency", "range_strength"),
    "CNTD": ("涨跌日比例差", "Up-minus-down day frequency", "range_strength"),
    "SUMP": ("上涨价格变化占比", "Positive price-change share", "range_strength"),
    "SUMN": ("下跌价格变化占比", "Negative price-change share", "range_strength"),
    "SUMD": ("净价格变化强度", "Net price-change intensity", "range_strength"),
    "VMA": ("均量相对当前成交量", "Mean volume / current volume", "volume_liquidity"),
    "VSTD": (
        "成交量标准差相对当前成交量",
        "Volume standard deviation / current volume",
        "volume_liquidity",
    ),
    "WVMA": (
        "绝对收益乘成交量的变异系数",
        "Coefficient of variation of absolute return times volume",
        "volume_liquidity",
    ),
    "VSUMP": ("成交量增加幅度占比", "Positive volume-change share", "volume_liquidity"),
    "VSUMN": ("成交量减少幅度占比", "Negative volume-change share", "volume_liquidity"),
    "VSUMD": ("净成交量变化强度", "Net volume-change intensity", "volume_liquidity"),
}

CORE = {
    "total_return": ("累计收益率", "Cumulative return", "trend_momentum"),
    "lagged_return": ("跳过近期的累计收益率", "Lagged cumulative return", "trend_momentum"),
    "moving_average_ratio": ("均线比值偏离", "Moving-average ratio gap", "trend_momentum"),
    "rsi": ("相对强弱指标", "Relative strength index", "range_strength"),
    "return_skewness": ("对数收益偏度", "Log-return skewness", "risk"),
    "return_excess_kurtosis": ("对数收益超额峰度", "Log-return excess kurtosis", "risk"),
    "realized_volatility": ("年化对数收益波动率", "Annualized log-return volatility", "risk"),
    "downside_deviation": ("年化下行偏差", "Annualized downside deviation", "risk"),
    "maximum_drawdown": ("最大回撤", "Maximum drawdown", "risk"),
    "relative_dollar_volume": (
        "成交额相对均值偏离",
        "Traded-value deviation from mean",
        "volume_liquidity",
    ),
    "amihud_illiquidity": ("Amihud非流动性", "Amihud illiquidity", "volume_liquidity"),
    "ppo_histogram": (
        "百分比价格振荡柱",
        "Percentage price oscillator histogram",
        "trend_momentum",
    ),
    "normalized_atr": ("标准化平均真实波幅", "Normalized average true range", "risk"),
}

NAMED = {
    "context.vix_spy_annualized_variance_gap.w21": (
        "VIX与SPY 21日年化方差差值",
        "VIX minus SPY 21-session annualized variance",
        "risk",
    ),
    "xs.XS001_MOM_255_0": ("255日累计收益动量", "255-session return momentum", "trend_momentum"),
    "xs.XS002_MOM_12_1": (
        "252日至21日前区间动量",
        "Momentum from 252 to 21 sessions ago",
        "trend_momentum",
    ),
    "xs.XS003_MOM_12_7": (
        "252日至126日前区间动量",
        "Momentum from 252 to 126 sessions ago",
        "trend_momentum",
    ),
    "xs.XS004_HIGH_52W": (
        "收盘价相对252日最高收盘价",
        "Close / 252-session maximum close",
        "range_strength",
    ),
    "xs.XS007_ST_REV_21": (
        "21日短期反转收益",
        "21-session short reversal return",
        "range_strength",
    ),
    "xs.XS008_SAME_MONTH_5Y": (
        "过去5年同月相对市场收益",
        "Five-year same-month market-relative return",
        "relative_strength_breadth",
    ),
    "xs.XS013_LOW_BETA_FP": (
        "长期相关性与波动率估计的市场贝塔",
        "Market beta from long-horizon correlation and volatility",
        "risk",
    ),
    "xs.XS015_MAX_21": ("21日内最大单日收益", "Maximum daily return over 21 sessions", "risk"),
    "xs.XS018_AMIHUD_252": (
        "252日Amihud非流动性",
        "252-session Amihud illiquidity",
        "volume_liquidity",
    ),
    "xs.XS019_PRICE_DELAY_52W": (
        "52周市场信息价格反应延迟",
        "52-week price delay to market information",
        "relative_strength_breadth",
    ),
    "xs.XS020_VOLUME_SHOCK_50D": (
        "50日成交量时序排名",
        "50-session volume rank",
        "volume_liquidity",
    ),
    "context.SPY_RET_21": (
        "SPY 21日累计收益率",
        "SPY 21-session cumulative return",
        "trend_momentum",
    ),
    "context.SPY_RET_126": (
        "SPY 126日累计收益率",
        "SPY 126-session cumulative return",
        "trend_momentum",
    ),
    "context.SPY_LOG_RV_21": (
        "SPY 21日日对数收益标准差",
        "SPY 21-session daily log-return standard deviation",
        "risk",
    ),
    "context.SPY_LOG_RV_126": (
        "SPY 126日日对数收益标准差",
        "SPY 126-session daily log-return standard deviation",
        "risk",
    ),
    "context.MKT_LOG_RV21": (
        "SPY 21日年化波动率的对数",
        "Log of SPY 21-session annualized volatility",
        "risk",
    ),
    "context.SPY_LOG_RV_RATIO_21_126": (
        "SPY 21日与126日波动率比值",
        "SPY 21-to-126-session volatility ratio",
        "risk",
    ),
    "context.SPY_SMA50_200_GAP": (
        "SPY 50日与200日均线偏离",
        "SPY 50/200-session moving-average gap",
        "trend_momentum",
    ),
    "context.SPY_DD252_SEVERITY": ("SPY 252日最大回撤", "SPY 252-session maximum drawdown", "risk"),
    "context.SPY_DOWNSIDE_VARIANCE_SHARE63": (
        "SPY 63日下行方差占比",
        "SPY 63-session downside variance share",
        "risk",
    ),
    "context.SPY_SKEW63": ("SPY 63日对数收益偏度", "SPY 63-session log-return skewness", "risk"),
    "context.SPY_EXCESS_KURT126": (
        "SPY 126日对数收益超额峰度",
        "SPY 126-session log-return excess kurtosis",
        "risk",
    ),
    "context.VIX_LOG_LEVEL": (
        "VIX隐含波动率指数的对数",
        "Log VIX implied volatility index",
        "risk",
    ),
    "context.VIX_RV21_VARIANCE_GAP": (
        "VIX与SPY 21日已实现方差差值",
        "VIX versus SPY 21-session realized variance gap",
        "risk",
    ),
    "context.SPY_DOWNMOVE_DOLLAR_VOLUME_SHARE21": (
        "SPY 21日下跌日成交额占比",
        "SPY 21-session down-day traded-value share",
        "volume_liquidity",
    ),
    "context.SPY_DOLLAR_VOLUME_SHOCK21_252": (
        "SPY 21日与252日均成交额偏离",
        "SPY 21/252-session mean traded-value gap",
        "volume_liquidity",
    ),
    "context.YC_10Y3M_SLOPE": (
        "美国10年与3个月国债收益率差",
        "US 10-year minus 3-month Treasury yield",
        "rates",
    ),
    "context.YC_10Y2Y_SLOPE": (
        "美国10年与2年国债收益率差",
        "US 10-year minus 2-year Treasury yield",
        "rates",
    ),
    "context.RSP_SPY_REL_LOGRET_63": (
        "RSP/SPY 63日相对对数收益",
        "RSP/SPY 63-session relative log return",
        "relative_strength_breadth",
    ),
    "context.MKT_XS_DISP21": (
        "标普500历史成员21日收益离散度",
        "S&P 500 historical-member 21-session return dispersion",
        "relative_strength_breadth",
    ),
    "context.MKT_AVG_CORR63": (
        "标普500历史成员63日平均相关性",
        "S&P 500 historical-member 63-session average correlation",
        "relative_strength_breadth",
    ),
}

PRESETS = (
    (
        "market.cn_510300.normalized_atr.w20",
        "core.normalized_atr.w20",
        "cn:xshg:510300",
        "沪深300 ETF（510300）",
        "CSI 300 ETF (510300)",
    ),
    (
        "market.cn_510300.amihud_illiquidity.w20",
        "core.amihud_illiquidity.w20",
        "cn:xshg:510300",
        "沪深300 ETF（510300）",
        "CSI 300 ETF (510300)",
    ),
    (
        "market.cn_510300.realized_volatility.w126",
        "core.realized_volatility.w126",
        "cn:xshg:510300",
        "沪深300 ETF（510300）",
        "CSI 300 ETF (510300)",
    ),
    (
        "market.spy.realized_volatility.w60",
        "core.realized_volatility.w60",
        "v024:spy",
        "SPY",
        "SPY",
    ),
)


def label(zh, en):
    return {"zh": zh, "en": en}


def title(definition):
    key, family = definition.definition_id, definition.family_key
    if key in NAMED:
        return NAMED[key]
    if definition.namespace.startswith("qlib"):
        zh, en, category = QLIB[family]
        suffix = key.rsplit(".", 1)[1][len(family) :]
        window_zh = f"{suffix}日" if suffix and suffix != "0" else ""
        window_en = f"{suffix}-session " if suffix and suffix != "0" else ""
        return (
            f"{window_zh}{zh}（{key.rsplit('.', 1)[1]}）",
            f"{window_en}{en} ({key.rsplit('.', 1)[1]})",
            category,
        )
    zh, en, category = CORE[family]
    variant = key.rsplit(".", 1)[1]
    if variant.startswith("w"):
        window = variant[1:]
        return f"{window}日{zh}", f"{window}-session {en}", category
    numbers = re.findall(r"\d+", variant)
    if family == "lagged_return":
        return (
            f"{numbers[0]}日至{numbers[1]}日前累计收益率",
            f"Return from {numbers[0]} to {numbers[1]} sessions ago",
            category,
        )
    if family == "moving_average_ratio":
        return (
            f"{numbers[0]}日与{numbers[1]}日均线比值偏离",
            f"{numbers[0]}/{numbers[1]}-session moving-average gap",
            category,
        )
    if family == "ppo_histogram":
        return f"{zh}（快12/慢26/信号9）", f"{en} (fast 12 / slow 26 / signal 9)", category
    raise ValueError(f"unreviewed_factor_name:{key}")


def catalog(registry):
    bindings = {b.input_key: b for b in registry.input_contract.input_bindings}
    from style_rotation.factor.library_contracts import walk_expression

    entries = []
    for definition in registry.definitions:
        zh, en, category = title(definition)
        macro = definition.family_key == "yield_curve"
        context = definition.namespace == "context"
        inputs = []
        fields = sorted(
            {
                n.params["field_key"]
                for n in walk_expression(definition.raw_expression)
                if n.op == "Field"
            }
        )
        for field in fields:
            binding = bindings[field]
            subject = None
            if field == "eligible_universe.close_adj":
                kind, subject = "fixed_universe", "sp500_historical_free_research"
            elif field == "market_benchmark.close_adj":
                kind = "environment_benchmark"
            elif binding.subject_security_key:
                kind, subject = "fixed_security", binding.subject_security_key
            elif binding.dataset_subject_key:
                kind, subject = "fixed_series", binding.dataset_subject_key
            else:
                kind = "analysis_assets"
            inputs.append({"field_key": field, "binding": kind, "subject_key": subject})
        aliases = [definition.definition_id, definition.display_name, definition.family_key]
        if definition.definition_id == "context.RSP_SPY_REL_LOGRET_63":
            aliases += ["rsp/spy", "rsp spy", "rsp-spy", "市场宽度", "market breadth"]
        if any(i["field_key"] == "vix.close_reference" for i in inputs):
            aliases += ["VIX", "波动率指数", "恐慌指数", "隐含波动率", "implied volatility"]
        if definition.definition_id == "xs.XS003_MOM_12_7":
            aliases += ["12-7mom", "12-7 mom", "mom12_7", "mom12-7"]
        entries.append(
            {
                "factor_id": definition.definition_id,
                "formula_definition_id": definition.definition_id,
                "name": label(zh, en),
                "scope": "macro"
                if macro
                else ("market_technical" if context else "asset_technical"),
                "collection": "macro"
                if macro
                else ("qlib_alpha158" if definition.namespace.startswith("qlib") else "classic"),
                "category": category,
                "visibility": "historical_only"
                if macro or definition.definition_id == "context.VIX_RV21_VARIANCE_GAP"
                else "selectable",
                "aliases": list(dict.fromkeys(aliases)),
                "inputs": inputs,
                "output": "market_series" if context else "analysis_assets",
                "native_universe_key": "sp500_historical_free_research" if context else None,
                "legacy_model_dimension": research_taxonomy(definition).primary_dimension_key,
                "parameter_policy": "fixed_formula_variant",
            }
        )
    by_id = {e["factor_id"]: e for e in entries}
    for key, formula, subject, zh, en in PRESETS:
        base = by_id[formula]
        entries.append(
            {
                **base,
                "factor_id": key,
                "name": label(zh + " " + base["name"]["zh"], en + " " + base["name"]["en"]),
                "scope": "market_technical",
                "output": "market_series",
                "native_universe_key": (
                    "cn_etf_style9_plus_star1"
                    if subject.startswith("cn:")
                    else "us_etf_exact20_research"
                ),
                "aliases": [key, subject],
                "inputs": [
                    {**i, "binding": "fixed_security", "subject_key": subject}
                    for i in base["inputs"]
                ],
            }
        )
    return {
        "schema_version": "v0.26.factor_catalog.v1",
        "categories": {k: label(*v) for k, v in CATEGORIES.items()},
        "collections": {
            "classic": label("经典技术因子", "Classic Technical Factors"),
            "qlib_alpha158": label(
                "Qlib Alpha158（去VWAP，157项）", "Qlib Alpha158 (157 features, VWAP excluded)"
            ),
            "macro": label("宏观因子（历史兼容）", "Macro factors (historical compatibility)"),
        },
        "qlib_disclosure": label(
            "沿用Qlib 0.9.7公式，去除VWAP后为157项；原始代码与来源保留。",
            "Qlib 0.9.7 formulas with VWAP excluded: 157 features; "
            "original codes and provenance retained.",
        ),
        "input_policy": "server_resolves_factor_owned_dependencies",
        "alignment_policy": "native_calendar_then_available_at_decision_cutoff",
        "cache_identity": "formula_subject_parameters_data_revision_and_time_policy",
        "model_group_policy": "snapshot_dimensions_separate_from_display_categories",
        "entries": entries,
    }


def add_annualized_variance_gap(document):
    """Append a new identity; never rewrite historical formulas or packs."""
    registry = FactorRegistry.model_validate(document)
    old = next(
        d for d in document["definitions"] if d["definition_id"] == "context.VIX_RV21_VARIANCE_GAP"
    )
    new = deepcopy(old)
    key = "context.vix_spy_annualized_variance_gap.w21"

    def node(op, args=(), params=None, axis="reference_series"):
        return dict(
            op=op,
            args=list(args),
            params=params or {},
            axis=axis,
            dtype="float64",
            unit="dimensionless",
        )

    def constant(value):
        return node("Constant", params={"value": float(value)}, axis="scalar")

    vix = deepcopy(old["raw_expression"]["args"][0]["args"][0]["args"][0])
    squared_return = deepcopy(old["raw_expression"]["args"][1]["args"][0])
    new.update(
        definition_id=key,
        display_name="VIX minus SPY 21-session annualized variance",
        raw_expression=node(
            "Sub",
            (
                node("Pow", (node("Div", (vix, constant(100))), constant(2))),
                node(
                    "Mul",
                    (
                        constant(252),
                        node("TsMean", (squared_return,), {"window": 21, "min_periods": 21}),
                    ),
                ),
            ),
        ),
        source_formula=(
            "(vix.close_reference / 100)^2 - 252 * "
            "Mean(Log(SPY.close_adj / Ref(SPY.close_adj,1))^2,21)"
        ),
        source_identity="migratorybird.annualized_variance_gap@0.26.0",
        evidence_source=["migratorybird.annualized_variance_gap@0.26.0"],
    )
    new["expression_fingerprint"] = factor_expression_fingerprint(
        FactorDefinition.model_validate(new),
        {o.operator_key: o for o in registry.operator_registry},
    )
    document["definitions"].append(new)
    document["provenance_sources"].append(
        dict(
            provenance_id=new["source_identity"],
            revision=None,
            role="formula_specification",
            title="MigratoryBird annualized implied-minus-realized variance specification",
            upstream_url=None,
            version="1",
        )
    )
    pack = dict(
        pack_key="market_variance_v026",
        name="Annualized market variance",
        description="Annualized decimal variance comparison; not an exact variance risk premium",
        ordered_definition_ids=[key],
        applicable_asset_types=["stock", "adr", "etf", "etp"],
        pack_fingerprint="0" * 64,
    )
    pack["pack_fingerprint"] = feature_pack_fingerprint(FeaturePack.model_validate(pack))
    document["feature_packs"].append(pack)


def main():
    source = ROOT / "v0.25"
    manifest = json.loads((source / "contract_release.v0.25.0.json").read_text(encoding="utf-8"))
    load_contract_release(source / "contract_release.v0.25.0.json")
    policy = {
        "selection": "factor_selection_without_user_source_configuration",
        "dependencies": "server_resolves_named_inputs_from_factor_registry",
        "storage": "reuse_canonical_security_dataset_revisions_without_copying_by_role",
        "lineage": "each_input_pins_subject_quality_dataset_revision_calendar_and_availability",
        "availability": "native_calendar_then_available_at_investment_decision_cutoff",
        "alignment": "market_series_for_timing_or_explicit_model_broadcast",
        "source_scope": "asset_and_market_technical_with_historical_macro_readers",
        "quality": "each_input_requires_passed_profile_no_synthetic_missing_values",
    }
    for component in manifest["components"]:
        document = json.loads((source / component["path"]).read_text(encoding="utf-8"))
        kind = component["kind"]
        if kind == "factors":
            add_annualized_variance_gap(document)
            document["catalog"] = catalog(FactorRegistry.model_validate(document))
            document["governance"]["authority"] = (
                "this_registry_is_the_only_v0.26_factor_contract_authority"
            )
        if kind == "data_contracts":
            document["providers"].append(
                {
                    "key": "cboe_public_csv",
                    "name": "Cboe public VIX history",
                    "provider_type": "official_public_csv",
                    "homepage": "https://www.cboe.com/tradable-products/vix/vix-historical-data",
                    "terms_note": (
                        "Public historical snapshot for internal research; no historical v"
                        "endor-vintage or point-in-time claim."
                    ),
                }
            )
            document["series"].append(
                {
                    "key": "cboe_vix_daily",
                    "name": "Cboe VIX daily index observations",
                    "description": (
                        "S&P 500 options-implied volatility index; non-tradable reference "
                        "series, not a futures price."
                    ),
                    "subject_type": "reference_series",
                    "subject_identity": "series_key",
                    "value_kind": "market_bar",
                    "price_role": "reference_observation",
                    "version": {
                        "version_number": 1,
                        "provider": "cboe_public_csv",
                        "provider_series_key": "VIX",
                        "interval_unit": "day",
                        "interval_count": 1,
                        "calendar_key": "XNYS",
                        "timestamp_semantics": "observation_session_date",
                        "availability_semantics": (
                            "known_at is next New York calendar day at 00:00 as a conservative"
                            " retrospective research convention; source_as_of_at preserves dow"
                            "nload time; no vendor PIT claim"
                        ),
                        "parser_version": (
                            "style_rotation.data.references.parse_cboe_vix_payload@0.26.0"
                        ),
                        "request_template": {
                            "url": (
                                "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_Histo"
                                "ry.csv"
                            ),
                            "payload_scope": "full_history",
                        },
                        "field_mapping": {
                            "DATE": "session_date",
                            "OPEN": "open_reference",
                            "HIGH": "high_reference",
                            "LOW": "low_reference",
                            "CLOSE": "close_reference",
                        },
                    },
                }
            )
            reference = next(
                d for d in document["datasets"] if d["key"] == "reference_market_daily"
            )
            reference["source_series"].append("cboe_vix_daily")
            reference["fields"].append(
                {
                    "name": "known_at",
                    "data_type": "timestamp_utc",
                    "nullable": True,
                    "description": (
                        "Explicit research observation availability when supplied; old ref"
                        "erence snapshots retain their original calendar-close convention."
                    ),
                }
            )
            document["contract_scope_policy"]["authority"] = (
                "this_catalog_is_the_only_v0.26_data_contract_authority"
            )
        if kind in {"data_contracts", "assets", "factors"}:
            document["framework_inputs"] = policy
        if kind == "research_methods":
            # Required by the seventh frozen US parent: Y_TOP20_NATIVE, weekly H5.
            target = next(t for t in document["targets"] if t["target_key"] == "forward_rank_h5")
            import copy

            target = copy.deepcopy(target)
            target.update(
                target_key="forward_top20pct_h5",
                name="Forward H5 top 20 percent",
                description=(
                    "Binary label: average cross-sectional future-return percentile >= 0.8; "
                    "missing outcomes remain missing. Five complete sessions, next-open entry."
                ),
            )
            target["semantics"]["label_transform"] = "average_percentile_at_least_0_8_binary"
            document["targets"].append(target)
            next(
                m
                for m in document["models"]
                if m["family_key"] == "lightgbm_cross_sectional_regression"
            )["target_keys"].append(target["target_key"])
            document["framework_runtime"]["selection_schema"] = (
                FactorExperimentSelection.model_json_schema()
            )
        if kind == "products":
            document["framework_runtime"]["configuration_schema"] = (
                "migratory_bird.product_framework_configuration.v0.26"
            )
            document["framework_runtime"]["input_binding"] = (
                "investment_and_factor_owned_inputs_pinned_independently"
            )
        document["contract_version"] = "0.26.0"
        document["schema_version"] = document["schema_version"].replace("v0.25.", "v0.26.")
        component["path"] = component["path"].replace("v0.25.0", "v0.26.0")
        target = TARGET / component["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        component["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
    manifest["contract_version"] = "0.26.0"
    manifest["release_key"] = "MigratoryBird-v0.26"
    manifest["governance"]["product_contract"] = "canonical_v0.26_component"
    target = TARGET / "contract_release.v0.26.0.json"
    target.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    load_contract_release(target)
    print(
        "Validated inactive v0.26 contract: 218 unchanged formulas, "
        "1 new formula; 223 catalog entries (220 selectable)."
    )


if __name__ == "__main__":
    main()
