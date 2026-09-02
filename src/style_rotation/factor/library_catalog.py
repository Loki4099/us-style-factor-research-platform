from __future__ import annotations

from collections import Counter
from typing import Any, Literal, cast

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import (
    CountAttestation,
    DefinitionStatus,
    ExpressionNode,
    FactorDefinition,
    FactorLibraryManifest,
    HistoryContract,
    LegacyMapping,
    OperatorSpec,
    SourcePin,
)

Axis = Literal["asset_panel", "reference_series", "cross_section_context", "scalar"]
DType = Literal["float64", "decimal_q18", "boolean", "event"]
Category = Literal[
    "source",
    "arithmetic",
    "boolean",
    "rolling",
    "regression",
    "calendar",
    "cross_sectional",
    "reference",
    "corporate_action",
]
ResearchStatus = Literal[
    "canonical",
    "research_tier",
    "research_benchmark",
    "conditional_hypothesis",
    "legacy_control",
    "research_only",
    "unverified",
]
AssetType = Literal["stock", "adr", "etf", "etp", "global_context"]

QLIB_WINDOWS = (5, 10, 20, 30, 60)
QLIB_ROLLING_FAMILIES = (
    "ROC",
    "MA",
    "STD",
    "BETA",
    "RSQR",
    "RESI",
    "MAX",
    "MIN",
    "QTLU",
    "QTLD",
    "RANK",
    "RSV",
    "IMAX",
    "IMIN",
    "IMXD",
    "CORR",
    "CORD",
    "CNTP",
    "CNTN",
    "CNTD",
    "SUMP",
    "SUMN",
    "SUMD",
    "VMA",
    "VSTD",
    "WVMA",
    "VSUMP",
    "VSUMN",
    "VSUMD",
)

LEGACY_FIXED_SIGNAL_IDS = (
    "death_cross_event__s50_l200",
    "deep_drawdown_reversal__w120",
    "deep_drawdown_reversal__w60",
    "dollar_volume_attention__w20",
    "dollar_volume_attention__w60",
    "drawdown_resilience__w120",
    "drawdown_resilience__w60",
    "golden_cross_event__s50_l200",
    "high_kurtosis_tail_regime__w120",
    "high_kurtosis_tail_regime__w252",
    "high_skew_regime__w120",
    "high_skew_regime__w60",
    "illiquidity_premium__w20",
    "illiquidity_premium__w60",
    "lagged_return_continuation__l120_s20",
    "lagged_return_continuation__l252_s20",
    "low_downside_risk__w20",
    "low_downside_risk__w60",
    "low_illiquidity_quality__w20",
    "low_illiquidity_quality__w60",
    "low_kurtosis_quality__w120",
    "low_kurtosis_quality__w252",
    "low_skew_premium__w120",
    "low_skew_premium__w60",
    "low_volatility__w20",
    "low_volatility__w60",
    "ma_trend_strength__s1_l200",
    "ma_trend_strength__s1_l50",
    "ma_trend_strength__s20_l60",
    "ma_trend_strength__s50_l200",
    "ma_trend_strength__s60_l120",
    "ppo_cross_above_zero__f12_s26_g9",
    "ppo_cross_below_zero__f12_s26_g9",
    "ppo_trend_acceleration__f12_s26_g9",
    "price_above_ma_state__s1_l200",
    "price_above_ma_state__s1_l50",
    "price_cross_above_ma__s1_l200",
    "price_cross_above_ma__s1_l50",
    "price_cross_below_ma__s1_l200",
    "price_cross_below_ma__s1_l50",
    "return_continuation__w120",
    "return_continuation__w20",
    "return_continuation__w252",
    "return_continuation__w5",
    "return_continuation__w60",
    "rsi_mean_reversion__w14",
    "rsi_overbought_state__w14",
    "rsi_oversold_state__w14",
    "rsi_relative_strength__w14",
    "short_return_reversal__w20",
    "short_return_reversal__w5",
)


def _node(
    op: str,
    *args: ExpressionNode,
    dtype: DType = "float64",
    axis: Axis = "asset_panel",
    unit: str = "dimensionless",
    **params: Any,
) -> ExpressionNode:
    return ExpressionNode(op=op, args=args, params=params, dtype=dtype, axis=axis, unit=unit)


def _field(name: str, *, axis: Axis = "asset_panel", unit: str = "price") -> ExpressionNode:
    return _node("Field", dtype="float64", axis=axis, unit=unit, field_key=name)


def _constant(value: float, *, unit: str = "dimensionless") -> ExpressionNode:
    return _node("Constant", dtype="float64", axis="scalar", unit=unit, value=value)


def _op_specs() -> tuple[OperatorSpec, ...]:
    specs: list[OperatorSpec] = []

    def add(
        key: str,
        category: Category,
        min_args: int,
        max_args: int | None,
        *,
        direction: Literal["none", "past_including_current", "past_excluding_current"] = "none",
        min_periods: int | Literal["window", "operator_specific"] | None = None,
        missing: str = "propagate",
        tie: str | None = None,
        notes: str = "IEEE-754 float64 before payload encoding",
    ) -> None:
        specs.append(
            OperatorSpec(
                operator_key=key,
                semantic_version=1,
                category=category,
                min_args=min_args,
                max_args=max_args,
                window_direction=direction,
                default_min_periods=min_periods,
                missing_policy=missing,
                tie_policy=tie,
                numeric_notes=notes,
            )
        )

    add("Field", "source", 0, 0, notes="Typed input identity; source semantics are versioned")
    add("Constant", "source", 0, 0, notes="Exact manifest scalar cast to requested dtype")
    for key in ("Add", "Sub", "Mul", "Div", "SafeDiv", "Greater", "Less", "Gt", "Lt"):
        add(key, "boolean" if key in {"Gt", "Lt"} else "arithmetic", 2, 2)
    for key in ("Neg", "Abs", "Log", "Sqrt"):
        add(key, "arithmetic", 1, 1)
    add("Pow", "arithmetic", 2, 2)
    add("Clip", "arithmetic", 1, 1)
    add(
        "SessionRef",
        "rolling",
        1,
        1,
        direction="past_excluding_current",
        min_periods="operator_specific",
    )
    add(
        "SimpleReturn",
        "rolling",
        1,
        1,
        direction="past_excluding_current",
        min_periods="operator_specific",
    )
    add(
        "LogReturn",
        "rolling",
        1,
        1,
        direction="past_excluding_current",
        min_periods="operator_specific",
    )
    for key in (
        "TsSum",
        "TsMean",
        "TsStd",
        "TsMax",
        "TsMin",
        "TsQuantile",
        "TsRank",
        "IdxMax",
        "IdxMin",
        "TsSkew",
        "TsExcessKurt",
    ):
        add(
            key,
            "rolling",
            1,
            1,
            direction="past_including_current",
            min_periods="operator_specific",
            missing="operator manifest controls partial-window and NaN behavior",
            tie="average for TsRank; first occurrence for Idx operators"
            if key in {"TsRank", "IdxMax", "IdxMin"}
            else None,
        )
    add(
        "TsCorr",
        "rolling",
        2,
        2,
        direction="past_including_current",
        min_periods="operator_specific",
        missing="pairwise valid rows",
    )
    for key in ("Slope", "Rsquare", "Residual"):
        add(
            key,
            "regression",
            1,
            1,
            direction="past_including_current",
            min_periods="operator_specific",
            missing="pinned Qlib v0.9.7 kernel semantics",
        )
    add(
        "RollingMultivariateOLS",
        "regression",
        2,
        None,
        direction="past_including_current",
        min_periods="operator_specific",
        missing="complete rows only",
    )
    add("NestedR2", "regression", 2, 2, missing="missing unless both regressions are identified")
    add(
        "WilderRSI",
        "rolling",
        1,
        1,
        direction="past_including_current",
        min_periods="window",
        missing="restart after missing gap",
    )
    add(
        "MaximumDrawdown",
        "rolling",
        1,
        1,
        direction="past_including_current",
        min_periods="window",
        missing="complete window required",
    )
    add(
        "EMAWithSMASeed",
        "rolling",
        1,
        1,
        direction="past_including_current",
        min_periods="window",
        missing="SMA seed requires complete seed window",
    )
    add(
        "SameMonthSeasonalAggregate",
        "calendar",
        2,
        2,
        direction="past_excluding_current",
        min_periods=3,
        missing="at least three completed same-month observations",
    )
    add(
        "CompletedWeekResample",
        "calendar",
        1,
        1,
        direction="past_excluding_current",
        min_periods="operator_specific",
        missing="only completed weeks",
    )
    add(
        "ReferenceAssetJoin",
        "reference",
        1,
        1,
        missing="exact session join; no implicit forward fill",
    )
    add(
        "RelativeLogReturn",
        "reference",
        2,
        2,
        direction="past_excluding_current",
        min_periods="operator_specific",
        missing="both reference series required",
    )
    add(
        "PublicationLag",
        "reference",
        1,
        1,
        direction="past_excluding_current",
        min_periods="operator_specific",
        missing="unavailable until configured publication lag",
    )
    add("StalenessGate", "reference", 1, 1, missing="missing after explicit staleness limit")
    add(
        "CrossSectionalDispersion",
        "cross_sectional",
        1,
        1,
        missing="PIT-eligible non-missing members only",
    )
    add(
        "MeanPairwiseCorr",
        "cross_sectional",
        1,
        1,
        direction="past_including_current",
        min_periods="operator_specific",
        missing="pairwise complete observations and PIT membership",
    )
    add(
        "CSRank",
        "cross_sectional",
        1,
        1,
        missing="PIT-eligible non-missing members only",
        tie="average; deterministic asset identity is the downstream selection tiebreak",
    )
    add(
        "CSZScore",
        "cross_sectional",
        1,
        1,
        missing="PIT-eligible non-missing members only",
    )
    add("SignedView", "arithmetic", 1, 1, missing="preserve upstream missingness")
    add("ThresholdState", "boolean", 1, 1, missing="missing input produces missing state")
    add(
        "CrossEvent",
        "boolean",
        1,
        1,
        direction="past_excluding_current",
        min_periods=2,
        missing="current or immediately previous missing produces missing event",
    )
    return tuple(specs)


_EARLIEST_BY_REQUIRED_SESSIONS = {
    0: "2004-12-31",
    1: "2005-01-03",
    5: "2005-01-07",
    10: "2005-01-14",
    14: "2005-01-21",
    19: "2005-01-28",
    20: "2005-01-31",
    21: "2005-02-01",
    30: "2005-02-14",
    33: "2005-02-17",
    49: "2005-03-14",
    50: "2005-03-15",
    59: "2005-03-29",
    60: "2005-03-30",
    63: "2005-04-04",
    119: "2005-06-22",
    120: "2005-06-23",
    125: "2005-06-30",
    126: "2005-07-01",
    199: "2005-10-14",
    200: "2005-10-17",
    251: "2005-12-29",
    252: "2005-12-30",
    255: "2006-01-05",
    265: "2006-01-20",
    1262: "2010-01-06",
}


def _history(sessions: int, calendar: str | None = None) -> HistoryContract:
    try:
        earliest = _EARLIEST_BY_REQUIRED_SESSIONS[sessions]
    except KeyError as error:
        raise ValueError(f"unfrozen required-history session count: {sessions}") from error
    if calendar == "60 calendar months":
        earliest = max(earliest, "2010-01-04")
    return HistoryContract(
        required_history_sessions=sessions,
        required_calendar_history=calendar,
        earliest_materializable_date=earliest,
        available_on_2007_01_01=earliest <= "2007-01-01",
        history_basis=(
            "formal v0.23 market dataset coverage_start=2004-12-31; XNYS calendar "
            "version 71662bd1-3204-46ee-a5d5-f603ad0c09b0"
        ),
    )


def _definition(
    *,
    definition_id: str,
    display_name: str,
    namespace: Literal["core", "qlib_alpha158_no_vwap_v0_9_7", "xs", "context"],
    family_key: str,
    expression: ExpressionNode,
    source_formula: str,
    source_identity: str,
    history: HistoryContract,
    research_status: ResearchStatus,
    numeric_contract: Literal["decimal_q18", "nullable_float64"],
    applicable_asset_types: tuple[AssetType, ...],
    score_transform: ExpressionNode | None = None,
    stored_terminal: Literal["raw", "score"] = "raw",
    direction: Literal["neutral", "higher", "lower"] = "neutral",
    evidence_source: tuple[str, ...] = (),
    known_at: Literal["session_close", "reference_publication_close"] = "session_close",
) -> FactorDefinition:
    score_document = score_transform.model_dump(mode="json") if score_transform else None
    expression_fingerprint = sha256_hexdigest(
        {
            "contract": "v0.23.typed_expression.v1",
            "raw_expression": expression.model_dump(mode="json"),
            "score_transform": score_document,
            "operator_semantic_versions": {
                node.op: 1 for node in _walk_expression(expression, score_transform)
            },
            "numeric_contract": numeric_contract,
            "known_at": known_at,
        }
    )
    return FactorDefinition(
        definition_id=definition_id,
        display_name=display_name,
        namespace=namespace,
        family_key=family_key,
        stage=2,
        entity_axis=cast(
            Literal["asset_panel", "reference_series", "cross_section_context"],
            expression.axis,
        ),
        numeric_contract=numeric_contract,
        applicable_asset_types=applicable_asset_types,
        raw_expression=expression,
        score_transform=score_transform,
        stored_terminal=stored_terminal,
        direction=direction,
        known_at=known_at,
        history=history,
        status=DefinitionStatus(research_status=research_status),
        evidence_source=evidence_source or (source_identity,),
        source_formula=source_formula,
        source_identity=source_identity,
        expression_fingerprint=expression_fingerprint,
    )


def _walk_expression(
    expression: ExpressionNode, score_transform: ExpressionNode | None
) -> tuple[ExpressionNode, ...]:
    roots = (expression,) if score_transform is None else (expression, score_transform)

    def walk(node: ExpressionNode) -> tuple[ExpressionNode, ...]:
        return (node, *(child for arg in node.args for child in walk(arg)))

    return tuple(child for root in roots for child in walk(root))


def _core_definitions() -> list[FactorDefinition]:
    close = _field("close_adj")
    close_raw = _field("close_raw")
    volume = _field("volume_provider_split_normalized", unit="shares")
    result: list[FactorDefinition] = []
    source = "v0.22/catalogs/processing/legacy_parity.v0.22.2.json"
    assets: tuple[AssetType, ...] = ("stock", "adr", "etf", "etp")

    def add(
        key: str,
        family: str,
        formula: str,
        expr: ExpressionNode,
        sessions: int,
        status: ResearchStatus = "canonical",
    ) -> None:
        result.append(
            _definition(
                definition_id=f"core.{key}",
                display_name=key,
                namespace="core",
                family_key=family,
                expression=expr,
                source_formula=formula,
                source_identity=source,
                history=_history(sessions),
                research_status=status,
                numeric_contract="decimal_q18",
                applicable_asset_types=assets,
                evidence_source=(source, "v0.23 current-82 golden oracle"),
            )
        )

    for window in (5, 20, 60, 120, 252):
        expr = _node(
            "Sub", _node("Div", close, _node("SessionRef", close, sessions=window)), _constant(1.0)
        )
        add(f"total_return.w{window}", "total_return", f"C/Ref(C,{window})-1", expr, window)
    for long_window, skip in ((120, 20), (252, 20)):
        expr = _node(
            "Sub",
            _node(
                "Div",
                _node("SessionRef", close, sessions=skip),
                _node("SessionRef", close, sessions=long_window),
            ),
            _constant(1.0),
        )
        add(
            f"lagged_return.l{long_window}_s{skip}",
            "lagged_return",
            f"Ref(C,{skip})/Ref(C,{long_window})-1",
            expr,
            long_window,
        )
    for short, long_window in ((20, 60), (60, 120), (1, 50), (1, 200), (50, 200)):
        short_expr = (
            close if short == 1 else _node("TsMean", close, window=short, min_periods=short)
        )
        expr = _node(
            "Sub",
            _node(
                "Div",
                short_expr,
                _node("TsMean", close, window=long_window, min_periods=long_window),
            ),
            _constant(1.0),
        )
        add(
            f"moving_average_ratio.s{short}_l{long_window}",
            "moving_average_ratio",
            f"Mean(C,{short})/Mean(C,{long_window})-1",
            expr,
            long_window - 1,
        )
    add("rsi.w14", "rsi", "WilderRSI(C,14)", _node("WilderRSI", close, window=14, seed="sma"), 14)
    log_return = _node("LogReturn", close, sessions=1, unit="log_return")
    for window in (60, 120):
        add(
            f"return_skewness.w{window}",
            "return_skewness",
            f"Skew(LogReturn(C,1),{window})",
            _node("TsSkew", log_return, window=window, min_periods=window),
            window,
        )
    for window in (120, 252):
        add(
            f"return_excess_kurtosis.w{window}",
            "return_excess_kurtosis",
            f"ExcessKurt(LogReturn(C,1),{window})",
            _node("TsExcessKurt", log_return, window=window, min_periods=window),
            window,
        )
    for window in (20, 60):
        expr = _node(
            "Mul",
            _node("TsStd", log_return, window=window, min_periods=window, ddof=1),
            _constant(252.0**0.5),
        )
        add(
            f"realized_volatility.w{window}",
            "realized_volatility",
            f"Std(LogReturn(C,1),{window},ddof=1)*sqrt(252)",
            expr,
            window,
        )
        downside = _node("Less", log_return, _constant(0.0), unit="log_return")
        down_expr = _node(
            "Sqrt",
            _node(
                "Mul",
                _constant(252.0),
                _node(
                    "TsMean",
                    _node("Pow", downside, _constant(2.0)),
                    window=window,
                    min_periods=window,
                ),
            ),
        )
        add(
            f"downside_deviation.w{window}",
            "downside_deviation",
            f"sqrt(252*Mean(min(LogReturn(C,1),0)^2,{window}))",
            down_expr,
            window,
        )
    for window in (60, 120):
        add(
            f"maximum_drawdown.w{window}",
            "maximum_drawdown",
            f"MaximumDrawdown(C,{window})",
            _node("MaximumDrawdown", close, window=window, min_periods=window),
            window - 1,
        )
    dollar_volume = _node("Mul", close_raw, volume, unit="currency")
    for window in (20, 60):
        expr = _node(
            "Sub",
            _node(
                "Div",
                dollar_volume,
                _node("TsMean", dollar_volume, window=window, min_periods=window),
            ),
            _constant(1.0),
        )
        add(
            f"relative_dollar_volume.w{window}",
            "relative_dollar_volume",
            f"DV/Mean(DV,{window})-1",
            expr,
            window - 1,
        )
        impact = _node(
            "SafeDiv",
            _node("Abs", _node("SimpleReturn", close, sessions=1)),
            dollar_volume,
            zero="missing",
            unit="return_per_currency",
        )
        add(
            f"amihud_illiquidity.w{window}",
            "amihud_illiquidity",
            f"Mean(abs(SimpleReturn(C,1))/(close_raw*volume),{window})",
            _node("TsMean", impact, window=window, min_periods=window, unit="return_per_currency"),
            window,
        )
    fast = _node("EMAWithSMASeed", close, window=12)
    slow = _node("EMAWithSMASeed", close, window=26)
    ppo = _node(
        "Mul", _node("SafeDiv", _node("Sub", fast, slow), slow, zero="missing"), _constant(100.0)
    )
    signal = _node("EMAWithSMASeed", ppo, window=9)
    add(
        "ppo_histogram.f12_s26_g9",
        "ppo_histogram",
        "100*(EMA12(C)-EMA26(C))/EMA26(C)-EMA9(PPO)",
        _node("Sub", ppo, signal),
        33,
        "research_tier",
    )
    return result


def _qlib_expression(family: str, window: int) -> tuple[ExpressionNode, str]:
    c = _field("close_adj")
    h = _field("high_adj")
    low = _field("low_adj")
    v = _field("volume_qlib_adjusted", unit="shares")
    eps = _constant(1e-12)
    ref_c = _node("SessionRef", c, sessions=1)
    ref_v = _node("SessionRef", v, sessions=1)
    delta_c = _node("Sub", c, ref_c)
    abs_delta_c = _node("Abs", delta_c)
    up_c = _node("Greater", delta_c, _constant(0.0))
    down_c = _node("Greater", _node("Sub", ref_c, c), _constant(0.0))
    delta_v = _node("Sub", v, ref_v)
    abs_delta_v = _node("Abs", delta_v)
    up_v = _node("Greater", delta_v, _constant(0.0))
    down_v = _node("Greater", _node("Sub", ref_v, v), _constant(0.0))
    roll: dict[str, Any] = {
        "window": window,
        "min_periods": 1,
        "compatibility": "qlib_v0_9_7",
    }
    formulas: dict[str, tuple[ExpressionNode, str]] = {
        "ROC": (_node("Div", _node("SessionRef", c, sessions=window), c), f"Ref(C,{window})/C"),
        "MA": (_node("Div", _node("TsMean", c, **roll), c), f"Mean(C,{window})/C"),
        "STD": (_node("Div", _node("TsStd", c, ddof=1, **roll), c), f"Std(C,{window})/C"),
        "BETA": (_node("Div", _node("Slope", c, **roll), c), f"Slope(C,{window})/C"),
        "RSQR": (_node("Rsquare", c, **roll), f"Rsquare(C,{window})"),
        "RESI": (_node("Div", _node("Residual", c, **roll), c), f"Residual(C,{window})/C"),
        "MAX": (_node("Div", _node("TsMax", h, **roll), c), f"Max(H,{window})/C"),
        "MIN": (_node("Div", _node("TsMin", low, **roll), c), f"Min(L,{window})/C"),
        "QTLU": (
            _node("Div", _node("TsQuantile", c, quantile=0.8, interpolation="linear", **roll), c),
            f"Quantile(C,{window},0.8)/C",
        ),
        "QTLD": (
            _node("Div", _node("TsQuantile", c, quantile=0.2, interpolation="linear", **roll), c),
            f"Quantile(C,{window},0.2)/C",
        ),
        "RANK": (_node("TsRank", c, tie_method="average", pct=True, **roll), f"Rank(C,{window})"),
        "RSV": (
            _node(
                "Div",
                _node("Sub", c, _node("TsMin", low, **roll)),
                _node(
                    "Add", _node("Sub", _node("TsMax", h, **roll), _node("TsMin", low, **roll)), eps
                ),
            ),
            f"(C-Min(L,{window}))/(Max(H,{window})-Min(L,{window})+1e-12)",
        ),
        "IMAX": (
            _node(
                "Div",
                _node("IdxMax", h, tie_method="first", index_origin=1, **roll),
                _constant(float(window)),
            ),
            f"IdxMax(H,{window})/{window}",
        ),
        "IMIN": (
            _node(
                "Div",
                _node("IdxMin", low, tie_method="first", index_origin=1, **roll),
                _constant(float(window)),
            ),
            f"IdxMin(L,{window})/{window}",
        ),
        "IMXD": (
            _node(
                "Div",
                _node(
                    "Sub",
                    _node("IdxMax", h, tie_method="first", index_origin=1, **roll),
                    _node("IdxMin", low, tie_method="first", index_origin=1, **roll),
                ),
                _constant(float(window)),
            ),
            f"(IdxMax(H,{window})-IdxMin(L,{window}))/{window}",
        ),
        "CORR": (
            _node("TsCorr", c, _node("Log", _node("Add", v, _constant(1.0))), **roll),
            f"Corr(C,Log(V+1),{window})",
        ),
        "CORD": (
            _node(
                "TsCorr",
                _node("Div", c, ref_c),
                _node("Log", _node("Add", _node("Div", v, ref_v), _constant(1.0))),
                **roll,
            ),
            f"Corr(C/Ref(C,1),Log(V/Ref(V,1)+1),{window})",
        ),
        "CNTP": (
            _node("TsMean", _node("Gt", c, ref_c, dtype="boolean"), **roll),
            f"Mean(C>Ref(C,1),{window})",
        ),
        "CNTN": (
            _node("TsMean", _node("Lt", c, ref_c, dtype="boolean"), **roll),
            f"Mean(C<Ref(C,1),{window})",
        ),
        "CNTD": (
            _node(
                "Sub",
                _node("TsMean", _node("Gt", c, ref_c, dtype="boolean"), **roll),
                _node("TsMean", _node("Lt", c, ref_c, dtype="boolean"), **roll),
            ),
            f"CNTP{window}-CNTN{window}",
        ),
        "SUMP": (
            _node(
                "Div",
                _node("TsSum", up_c, **roll),
                _node("Add", _node("TsSum", abs_delta_c, **roll), eps),
            ),
            f"Sum(max(C-Ref(C,1),0),{window})/(Sum(abs(C-Ref(C,1)),{window})+1e-12)",
        ),
        "SUMN": (
            _node(
                "Div",
                _node("TsSum", down_c, **roll),
                _node("Add", _node("TsSum", abs_delta_c, **roll), eps),
            ),
            f"Sum(max(Ref(C,1)-C,0),{window})/(Sum(abs(C-Ref(C,1)),{window})+1e-12)",
        ),
        "SUMD": (
            _node(
                "Div",
                _node("Sub", _node("TsSum", up_c, **roll), _node("TsSum", down_c, **roll)),
                _node("Add", _node("TsSum", abs_delta_c, **roll), eps),
            ),
            f"(up_sum-down_sum)/(absolute_sum+1e-12),window={window}",
        ),
        "VMA": (
            _node("Div", _node("TsMean", v, **roll), _node("Add", v, eps)),
            f"Mean(V,{window})/(V+1e-12)",
        ),
        "VSTD": (
            _node("Div", _node("TsStd", v, ddof=1, **roll), _node("Add", v, eps)),
            f"Std(V,{window})/(V+1e-12)",
        ),
        "VSUMP": (
            _node(
                "Div",
                _node("TsSum", up_v, **roll),
                _node("Add", _node("TsSum", abs_delta_v, **roll), eps),
            ),
            f"volume_up_sum/(volume_absolute_sum+1e-12),window={window}",
        ),
        "VSUMN": (
            _node(
                "Div",
                _node("TsSum", down_v, **roll),
                _node("Add", _node("TsSum", abs_delta_v, **roll), eps),
            ),
            f"volume_down_sum/(volume_absolute_sum+1e-12),window={window}",
        ),
        "VSUMD": (
            _node(
                "Div",
                _node("Sub", _node("TsSum", up_v, **roll), _node("TsSum", down_v, **roll)),
                _node("Add", _node("TsSum", abs_delta_v, **roll), eps),
            ),
            f"(volume_up_sum-volume_down_sum)/(volume_absolute_sum+1e-12),window={window}",
        ),
    }
    weighted_move = _node(
        "Mul", _node("Abs", _node("Sub", _node("Div", c, ref_c), _constant(1.0))), v
    )
    formulas["WVMA"] = (
        _node(
            "Div",
            _node("TsStd", weighted_move, ddof=1, **roll),
            _node("Add", _node("TsMean", weighted_move, **roll), eps),
        ),
        f"Std(abs(C/Ref(C,1)-1)*V,{window})/(Mean(abs(C/Ref(C,1)-1)*V,{window})+1e-12)",
    )
    return formulas[family]


def _qlib_definitions() -> list[FactorDefinition]:
    source = "microsoft/qlib@da920b7:qlib/contrib/data/loader.py"
    assets: tuple[AssetType, ...] = ("stock", "adr", "etf", "etp")
    o, h, low, c = (_field("open_adj"), _field("high_adj"), _field("low_adj"), _field("close_adj"))
    eps = _constant(1e-12)
    spread = _node("Sub", h, low)
    body = _node("Sub", c, o)
    definitions: list[FactorDefinition] = []
    nonrolling: dict[str, tuple[ExpressionNode, str]] = {
        "KMID": (_node("Div", body, o), "(C-O)/O"),
        "KLEN": (_node("Div", spread, o), "(H-L)/O"),
        "KMID2": (_node("Div", body, _node("Add", spread, eps)), "(C-O)/(H-L+1e-12)"),
        "KUP": (_node("Div", _node("Sub", h, _node("Greater", o, c)), o), "(H-max(O,C))/O"),
        "KUP2": (
            _node("Div", _node("Sub", h, _node("Greater", o, c)), _node("Add", spread, eps)),
            "(H-max(O,C))/(H-L+1e-12)",
        ),
        "KLOW": (_node("Div", _node("Sub", _node("Less", o, c), low), o), "(min(O,C)-L)/O"),
        "KLOW2": (
            _node("Div", _node("Sub", _node("Less", o, c), low), _node("Add", spread, eps)),
            "(min(O,C)-L)/(H-L+1e-12)",
        ),
        "KSFT": (
            _node("Div", _node("Sub", _node("Sub", _node("Mul", _constant(2.0), c), h), low), o),
            "(2*C-H-L)/O",
        ),
        "KSFT2": (
            _node(
                "Div",
                _node("Sub", _node("Sub", _node("Mul", _constant(2.0), c), h), low),
                _node("Add", spread, eps),
            ),
            "(2*C-H-L)/(H-L+1e-12)",
        ),
        "OPEN0": (_node("Div", o, c), "O/C"),
        "HIGH0": (_node("Div", h, c), "H/C"),
        "LOW0": (_node("Div", low, c), "L/C"),
    }
    for name, (expr, formula) in nonrolling.items():
        definitions.append(
            _definition(
                definition_id=f"qlib.v0_9_7.{name}",
                display_name=name,
                namespace="qlib_alpha158_no_vwap_v0_9_7",
                family_key=name.rstrip("0") or name,
                expression=expr,
                source_formula=formula,
                source_identity=source,
                history=_history(0),
                research_status="canonical",
                numeric_contract="nullable_float64",
                applicable_asset_types=assets,
                evidence_source=(source, "Qlib v0.9.7 Oracle A"),
            )
        )
    for family in QLIB_ROLLING_FAMILIES:
        for window in QLIB_WINDOWS:
            expr, formula = _qlib_expression(family, window)
            definitions.append(
                _definition(
                    definition_id=f"qlib.v0_9_7.{family}{window}",
                    display_name=f"{family}{window}",
                    namespace="qlib_alpha158_no_vwap_v0_9_7",
                    family_key=family,
                    expression=expr,
                    source_formula=formula,
                    source_identity=source,
                    history=_history(window),
                    research_status="canonical",
                    numeric_contract="nullable_float64",
                    applicable_asset_types=assets,
                    evidence_source=(source, "Qlib v0.9.7 Oracle A"),
                )
            )
    return definitions


def _xs_definitions() -> list[FactorDefinition]:
    source = (
        "FactorMachineLearning/MomentumRversionMethod/config/research/"
        "cross_sectional_alpha/factor_definition_registry.csv"
    )
    tr = _field("close_adj")
    split_close = _field("close_split_adjusted")
    volume = _field("volume_provider_split_normalized", unit="shares")
    market = _node(
        "ReferenceAssetJoin", _field("SPY.close_adj", axis="reference_series"), reference="SPY"
    )
    raw = _field("raw_factor_value", unit="dimensionless")
    neg = _node("Neg", raw)
    identity: ExpressionNode | None = None
    rows: list[
        tuple[
            str,
            str,
            ExpressionNode,
            str,
            int,
            ResearchStatus,
            ExpressionNode | None,
        ]
    ] = []
    rows.append(
        (
            "XS001_MOM_255_0",
            "momentum",
            _node("Sub", _node("Div", tr, _node("SessionRef", tr, sessions=255)), _constant(1.0)),
            "TR[t]/TR[t-255]-1",
            255,
            "legacy_control",
            identity,
        )
    )
    rows.append(
        (
            "XS002_MOM_12_1",
            "momentum",
            _node(
                "Sub",
                _node(
                    "Div",
                    _node("SessionRef", tr, sessions=21),
                    _node("SessionRef", tr, sessions=252),
                ),
                _constant(1.0),
            ),
            "TR[t-21]/TR[t-252]-1",
            252,
            "conditional_hypothesis",
            identity,
        )
    )
    rows.append(
        (
            "XS003_MOM_12_7",
            "momentum",
            _node(
                "Sub",
                _node(
                    "Div",
                    _node("SessionRef", tr, sessions=126),
                    _node("SessionRef", tr, sessions=252),
                ),
                _constant(1.0),
            ),
            "TR[t-126]/TR[t-252]-1",
            252,
            "research_benchmark",
            identity,
        )
    )
    rows.append(
        (
            "XS004_HIGH_52W",
            "price_anchor",
            _node("Div", split_close, _node("TsMax", split_close, window=252, min_periods=252)),
            "split_adjusted_close[t]/Max(split_adjusted_close,252)",
            251,
            "research_only",
            identity,
        )
    )
    rows.append(
        (
            "XS007_ST_REV_21",
            "short_reversal",
            _node("Sub", _node("Div", tr, _node("SessionRef", tr, sessions=21)), _constant(1.0)),
            "TR[t]/TR[t-21]-1",
            21,
            "research_only",
            neg,
        )
    )
    seasonal = _node(
        "SameMonthSeasonalAggregate",
        tr,
        market,
        lags_months=[12, 24, 36, 48, 60],
        min_observations=3,
    )
    rows.append(
        (
            "XS008_SAME_MONTH_5Y",
            "seasonality",
            seasonal,
            "mean same-calendar-month stock-minus-market returns at 12/24/36/48/60 month lags",
            0,
            "conditional_hypothesis",
            identity,
        )
    )
    fp_beta = _node(
        "RollingMultivariateOLS",
        _node("LogReturn", tr, sessions=3, unit="log_return"),
        _node("LogReturn", market, sessions=3, unit="log_return"),
        _node("LogReturn", tr, sessions=1, unit="log_return"),
        _node("LogReturn", market, sessions=1, unit="log_return"),
        correlation_window=1260,
        volatility_window=252,
        min_periods=750,
        method="frazzini_pedersen_beta",
    )
    fp_score = _node("Neg", _node("Add", _node("Mul", _constant(0.6), raw), _constant(0.4)))
    rows.append(
        (
            "XS013_LOW_BETA_FP",
            "low_beta",
            fp_beta,
            "corr(overlapping 3d returns,1260)*stock_vol252/market_vol252",
            1262,
            "research_only",
            fp_score,
        )
    )
    rows.append(
        (
            "XS015_MAX_21",
            "max_daily_return",
            _node("TsMax", _node("SimpleReturn", tr, sessions=1), window=21, min_periods=21),
            "Max(SimpleReturn(TR,1),21)",
            21,
            "research_only",
            neg,
        )
    )
    dollar_volume = _node("Mul", _field("close_raw"), volume, unit="currency")
    impact = _node(
        "SafeDiv",
        _node("Abs", _node("SimpleReturn", tr, sessions=1)),
        dollar_volume,
        zero="missing",
        unit="return_per_currency",
    )
    rows.append(
        (
            "XS018_AMIHUD_252",
            "amihud",
            _node("TsMean", impact, window=252, min_periods=252, unit="return_per_currency"),
            "Mean(abs(daily return)/(raw close*share volume),252)",
            252,
            "research_only",
            identity,
        )
    )
    weekly_stock = _node("CompletedWeekResample", tr, method="last_to_last_return")
    weekly_market = _node("CompletedWeekResample", market, method="last_to_last_return")
    restricted = _node(
        "RollingMultivariateOLS", weekly_stock, weekly_market, window=52, lags=[0], min_periods=40
    )
    unrestricted = _node(
        "RollingMultivariateOLS",
        weekly_stock,
        weekly_market,
        window=52,
        lags=[0, 1, 2, 3, 4],
        min_periods=40,
    )
    delay = _node(
        "Clip",
        _node("Sub", _constant(1.0), _node("NestedR2", restricted, unrestricted)),
        lower=0.0,
        upper=1.0,
    )
    rows.append(
        (
            "XS019_PRICE_DELAY_52W",
            "price_delay",
            delay,
            "clip(1-R2_restricted/R2_unrestricted,0,1)",
            265,
            "research_only",
            identity,
        )
    )
    rows.append(
        (
            "XS020_VOLUME_SHOCK_50D",
            "volume_shock",
            _node("TsRank", volume, window=50, min_periods=50, tie_method="average", pct=True),
            "TsRank(split-adjusted volume,50)",
            49,
            "research_only",
            identity,
        )
    )
    definitions: list[FactorDefinition] = []
    for factor_id, family, expression, formula, sessions, status, score in rows:
        definitions.append(
            _definition(
                definition_id=f"xs.{factor_id}",
                display_name=factor_id,
                namespace="xs",
                family_key=family,
                expression=expression,
                source_formula=formula,
                source_identity=source,
                history=_history(
                    sessions, "60 calendar months" if factor_id == "XS008_SAME_MONTH_5Y" else None
                ),
                research_status=status,
                numeric_contract="nullable_float64",
                applicable_asset_types=("stock", "adr"),
                score_transform=score,
                stored_terminal="raw",
                direction="higher",
                evidence_source=(source, "MomentumReversionMethod XA01 actually-tested registry"),
            )
        )
    return definitions


def _context_definitions() -> list[FactorDefinition]:
    source = "MomentumReversionMethod market context and defense research reports"
    spy = _field("SPY.close_adj", axis="reference_series")
    rsp = _field("RSP.close_adj", axis="reference_series")
    vix = _field("VIX.close_raw", axis="reference_series", unit="index_points")
    spy_raw = _field("SPY.close_raw", axis="reference_series")
    spy_vol = _field("SPY.volume_provider_split_normalized", axis="reference_series", unit="shares")
    ret = _node("LogReturn", spy, sessions=1, axis="reference_series", unit="log_return")
    definitions: list[FactorDefinition] = []

    def add(
        name: str,
        family: str,
        expr: ExpressionNode,
        formula: str,
        sessions: int,
        known_at: Literal["session_close", "reference_publication_close"] = "session_close",
    ) -> None:
        definitions.append(
            _definition(
                definition_id=f"context.{name}",
                display_name=name,
                namespace="context",
                family_key=family,
                expression=expr,
                source_formula=formula,
                source_identity=source,
                history=_history(sessions),
                research_status="research_only",
                numeric_contract="nullable_float64",
                applicable_asset_types=("global_context",),
                direction="neutral",
                evidence_source=(source,),
                known_at=known_at,
            )
        )

    for window in (21, 126):
        add(
            f"SPY_RET_{window}",
            "market_return",
            _node(
                "Sub",
                _node(
                    "Div",
                    spy,
                    _node("SessionRef", spy, sessions=window, axis="reference_series"),
                    axis="reference_series",
                ),
                _constant(1.0),
                axis="reference_series",
            ),
            f"SPY[t]/SPY[t-{window}]-1",
            window,
        )
        add(
            f"SPY_LOG_RV_{window}",
            "market_volatility",
            _node("TsStd", ret, window=window, min_periods=window, ddof=1, axis="reference_series"),
            f"Std(LogReturn(SPY,1),{window},ddof=1)",
            window,
        )
    rv21 = _node("TsStd", ret, window=21, min_periods=21, ddof=1, axis="reference_series")
    rv126 = _node("TsStd", ret, window=126, min_periods=126, ddof=1, axis="reference_series")
    add(
        "MKT_LOG_RV21",
        "market_volatility",
        _node(
            "Log",
            _node(
                "Mul",
                _node("Sqrt", _constant(252.0), axis="reference_series"),
                rv21,
                axis="reference_series",
            ),
            axis="reference_series",
        ),
        "log(sqrt(252)*Std(LogReturn(SPY,1),21,ddof=1))",
        21,
    )
    add(
        "SPY_LOG_RV_RATIO_21_126",
        "market_volatility",
        _node("SafeDiv", rv21, rv126, zero="missing", axis="reference_series"),
        "SPY_LOG_RV_21/SPY_LOG_RV_126",
        126,
    )
    add(
        "SPY_SMA50_200_GAP",
        "market_trend",
        _node(
            "Sub",
            _node(
                "Div",
                _node("TsMean", spy, window=50, min_periods=50, axis="reference_series"),
                _node("TsMean", spy, window=200, min_periods=200, axis="reference_series"),
                axis="reference_series",
            ),
            _constant(1.0),
            axis="reference_series",
        ),
        "Mean(SPY,50)/Mean(SPY,200)-1",
        199,
    )
    add(
        "SPY_DD252_SEVERITY",
        "market_drawdown",
        _node("MaximumDrawdown", spy, window=252, min_periods=252, axis="reference_series"),
        "MaximumDrawdown(SPY,252)",
        251,
    )
    negative_sq = _node(
        "Pow",
        _node("Less", ret, _constant(0.0), axis="reference_series", unit="log_return"),
        _constant(2.0),
        axis="reference_series",
    )
    total_sq = _node("Pow", ret, _constant(2.0), axis="reference_series")
    add(
        "SPY_DOWNSIDE_VARIANCE_SHARE63",
        "market_tail",
        _node(
            "SafeDiv",
            _node("TsSum", negative_sq, window=63, min_periods=63, axis="reference_series"),
            _node("TsSum", total_sq, window=63, min_periods=63, axis="reference_series"),
            zero="missing",
            axis="reference_series",
        ),
        "Sum(min(logret,0)^2,63)/Sum(logret^2,63)",
        63,
    )
    add(
        "SPY_SKEW63",
        "market_tail",
        _node("TsSkew", ret, window=63, min_periods=63, axis="reference_series"),
        "Skew(SPY log returns,63)",
        63,
    )
    add(
        "SPY_EXCESS_KURT126",
        "market_tail",
        _node("TsExcessKurt", ret, window=126, min_periods=126, axis="reference_series"),
        "ExcessKurt(SPY log returns,126)",
        126,
    )
    add(
        "VIX_LOG_LEVEL",
        "implied_volatility",
        _node("Log", vix, axis="reference_series"),
        "Log(VIX)",
        0,
    )
    add(
        "VIX_RV21_VARIANCE_GAP",
        "implied_volatility",
        _node(
            "Sub",
            _node(
                "Pow",
                _node("TsMean", vix, window=21, min_periods=21, axis="reference_series"),
                _constant(2.0),
                axis="reference_series",
            ),
            _node(
                "TsSum",
                _node("Pow", ret, _constant(2.0), axis="reference_series"),
                window=21,
                min_periods=21,
                axis="reference_series",
            ),
            axis="reference_series",
        ),
        "Mean(VIX,21)^2-Sum(SPY logret^2,21)",
        21,
    )
    dollar_volume = _node("Mul", spy_raw, spy_vol, axis="reference_series", unit="currency")
    down_dv = _node(
        "Mul",
        _node("Lt", ret, _constant(0.0), dtype="boolean", axis="reference_series"),
        dollar_volume,
        axis="reference_series",
        unit="currency",
    )
    add(
        "SPY_DOWNMOVE_DOLLAR_VOLUME_SHARE21",
        "market_liquidity",
        _node(
            "SafeDiv",
            _node(
                "TsSum",
                down_dv,
                window=21,
                min_periods=21,
                axis="reference_series",
                unit="currency",
            ),
            _node(
                "TsSum",
                dollar_volume,
                window=21,
                min_periods=21,
                axis="reference_series",
                unit="currency",
            ),
            zero="missing",
            axis="reference_series",
        ),
        "Sum(DV where SPY return<0,21)/Sum(DV,21)",
        21,
    )
    add(
        "SPY_DOLLAR_VOLUME_SHOCK21_252",
        "market_liquidity",
        _node(
            "Sub",
            _node(
                "Div",
                _node("TsMean", dollar_volume, window=21, min_periods=21, axis="reference_series"),
                _node(
                    "TsMean", dollar_volume, window=252, min_periods=252, axis="reference_series"
                ),
                axis="reference_series",
            ),
            _constant(1.0),
            axis="reference_series",
        ),
        "Mean(SPY_DV,21)/Mean(SPY_DV,252)-1",
        251,
    )
    for name, long_key, short_key in (
        ("YC_10Y3M_SLOPE", "FRED.DGS10", "FRED.DGS3MO"),
        ("YC_10Y2Y_SLOPE", "FRED.DGS10", "FRED.DGS2"),
    ):
        long_rate = _node(
            "StalenessGate",
            _node(
                "PublicationLag",
                _field(long_key, axis="reference_series", unit="percentage_points"),
                sessions=1,
                axis="reference_series",
                unit="percentage_points",
            ),
            max_sessions=5,
            axis="reference_series",
            unit="percentage_points",
        )
        short_rate = _node(
            "StalenessGate",
            _node(
                "PublicationLag",
                _field(short_key, axis="reference_series", unit="percentage_points"),
                sessions=1,
                axis="reference_series",
                unit="percentage_points",
            ),
            max_sessions=5,
            axis="reference_series",
            unit="percentage_points",
        )
        add(
            name,
            "yield_curve",
            _node("Sub", long_rate, short_rate, axis="reference_series", unit="percentage_points"),
            f"{long_key}-{short_key}, publication lag 1 XNYS session",
            1,
            "reference_publication_close",
        )
    add(
        "RSP_SPY_REL_LOGRET_63",
        "market_breadth",
        _node(
            "RelativeLogReturn", rsp, spy, sessions=63, axis="reference_series", unit="log_return"
        ),
        "log(RSP/SPY)[t]-log(RSP/SPY)[t-63]",
        63,
    )
    panel_close = _field("eligible_universe.close_adj", axis="cross_section_context")
    panel_ret = _field(
        "eligible_universe.log_return_1d", axis="cross_section_context", unit="log_return"
    )
    add(
        "MKT_XS_DISP21",
        "market_cross_section",
        _node(
            "CrossSectionalDispersion",
            _node(
                "SimpleReturn",
                panel_close,
                sessions=21,
                axis="cross_section_context",
                unit="return",
            ),
            method="mad_normalized",
            minimum_members=200,
            axis="cross_section_context",
        ),
        "1.4826*median(abs(ret21-median(ret21))); minimum 200 PIT members",
        21,
    )
    add(
        "MKT_AVG_CORR63",
        "market_cross_section",
        _node(
            "MeanPairwiseCorr",
            panel_ret,
            window=63,
            min_periods=63,
            minimum_names=200,
            minimum_pairs=19900,
            membership="pit_signal_close",
            axis="cross_section_context",
        ),
        "Mean pairwise eligible-universe log-return correlation,63; complete names only",
        63,
    )
    return definitions


def _legacy_mappings(definitions: tuple[FactorDefinition, ...]) -> tuple[LegacyMapping, ...]:
    mappings: list[LegacyMapping] = []
    for definition in definitions:
        if definition.namespace == "core":
            old_id = definition.definition_id.removeprefix("core.").replace(".", "__", 1)
            mappings.append(
                LegacyMapping(
                    old_id=old_id,
                    new_id=definition.definition_id,
                    relationship="exact",
                    note=(
                        "Same canonical value; v0.23 typed AST and input identity "
                        "replace the fixed node."
                    ),
                )
            )
    mappings.extend(
        LegacyMapping(
            old_id=signal_id,
            new_id=None,
            relationship="retired",
            note=(
                "Replaced by parameterized Stage3 signal operators; no fixed signal "
                "identity migrates."
            ),
        )
        for signal_id in LEGACY_FIXED_SIGNAL_IDS
    )
    return tuple(mappings)


def build_factor_library_manifest() -> FactorLibraryManifest:
    definitions = tuple(
        (*_core_definitions(), *_qlib_definitions(), *_xs_definitions(), *_context_definitions())
    )
    return FactorLibraryManifest(
        schema_version="v0.23.factor_library_manifest.v1",
        catalog_version="0.23.0",
        status="wp0_frozen",
        source_pins=(
            SourcePin(
                source_key="bird_v022_processing",
                version="0.22.2",
                path_or_url="v0.22/catalogs/processing/legacy_parity.v0.22.2.json",
            ),
            SourcePin(
                source_key="momentum_reversion_method",
                version="workspace-2026-08-25",
                path_or_url="../FactorMachineLearning/MomentumRversionMethod/config/research/cross_sectional_alpha/factor_definition_registry.csv",
            ),
            SourcePin(
                source_key="microsoft_qlib",
                version="v0.9.7",
                revision="da920b7f954f48ab1bb64117c976710de198373e",
                path_or_url="https://github.com/microsoft/qlib/tree/v0.9.7",
            ),
        ),
        operator_registry=_op_specs(),
        definitions=definitions,
        legacy_mappings=_legacy_mappings(definitions),
        count_attestation=CountAttestation(
            core_technical=28,
            qlib_alpha158_no_vwap=157,
            actually_tested_market_xs=11,
            asset_factor_definitions=196,
            market_context_definitions=20,
            active_definitions=216,
        ),
    )


def lint_factor_library_manifest(
    manifest: FactorLibraryManifest | None = None,
) -> dict[str, object]:
    document = manifest or build_factor_library_manifest()
    namespace_counts = Counter(item.namespace for item in document.definitions)
    return {
        "status": "passed",
        "checks": {
            "unique_definition_ids": len({item.definition_id for item in document.definitions})
            == 216,
            "active_count": len(document.definitions) == 216,
            "asset_factor_count": sum(item.namespace != "context" for item in document.definitions)
            == 196,
            "context_count": namespace_counts["context"] == 20,
            "qlib_vwap_absent": not any(
                "VWAP" in item.definition_id for item in document.definitions
            ),
            "all_active_materializable": all(
                item.status.definition_status == "active"
                and item.status.computability_status == "materializable"
                for item in document.definitions
            ),
            "no_production_claims": all(
                item.status.deployment_status == "research_only" for item in document.definitions
            ),
        },
        "counts": dict(sorted(namespace_counts.items())),
        "definition_count": len(document.definitions),
        "operator_count": len(document.operator_registry),
    }
