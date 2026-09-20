# ruff: noqa: E501
# Formula documentation deliberately keeps several bilingual sentences intact.
from __future__ import annotations

from collections.abc import Iterable

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import ExpressionNode, FactorDefinition, StrictModel


class FactorResearchTaxonomy(StrictModel):
    primary_dimension_key: str
    primary_dimension_zh: str
    primary_dimension_en: str
    subdimension_key: str
    subdimension_zh: str
    subdimension_en: str
    research_summary_zh: str
    research_summary_en: str
    caveats_zh: tuple[str, ...] = ()
    caveats_en: tuple[str, ...] = ()
    documentation_fingerprint: str


class FormulaSymbol(StrictModel):
    symbol: str
    meaning_zh: str
    meaning_en: str


class FormulaParameter(StrictModel):
    name: str
    value: str


class FormulaStep(StrictModel):
    ordinal: int
    operator_key: str
    formula_plain: str
    explanation_zh: str
    explanation_en: str


class FormulaDisplayDocument(StrictModel):
    formula_plain: str
    raw_formula_plain: str
    research_view_formula_plain: str | None = None
    stored_terminal: str
    symbol_legend: tuple[FormulaSymbol, ...]
    parameter_table: tuple[FormulaParameter, ...]
    formula_steps: tuple[FormulaStep, ...]
    research_view_steps: tuple[FormulaStep, ...] = ()
    display_fingerprint: str


_QLIB_TAXONOMY: tuple[tuple[set[str], tuple[str, str, str], tuple[str, str, str]], ...] = (
    (
        {"KMID", "KLEN", "KMID2", "KUP", "KUP2", "KLOW", "KLOW2", "KSFT", "KSFT2"},
        ("price_geometry", "K线与即期价格", "Price geometry"),
        ("candlestick_geometry", "K线几何", "Candlestick geometry"),
    ),
    (
        {"OPEN", "HIGH", "LOW"},
        ("price_geometry", "K线与即期价格", "Price geometry"),
        ("current_ohlc_position", "当前 OHLC 相对位置", "Current OHLC position"),
    ),
    (
        {"ROC", "MA"},
        ("trend_momentum", "趋势与动量", "Trend and momentum"),
        ("relative_trend", "相对趋势", "Relative trend"),
    ),
    (
        {"BETA", "RSQR", "RESI"},
        ("trend_momentum", "趋势与动量", "Trend and momentum"),
        ("linear_trend_fit", "线性趋势拟合", "Linear trend fit"),
    ),
    (
        {"IMAX", "IMIN", "IMXD"},
        ("trend_momentum", "趋势与动量", "Trend and momentum"),
        ("extrema_timing", "极值出现时序", "Extrema timing"),
    ),
    (
        {"MAX", "MIN", "QTLU", "QTLD", "RANK", "RSV"},
        ("range_strength", "区间位置与强弱", "Range position and strength"),
        ("range_position", "区间位置", "Range position"),
    ),
    (
        {"CNTP", "CNTN", "CNTD"},
        ("range_strength", "区间位置与强弱", "Range position and strength"),
        ("direction_frequency", "涨跌频率", "Direction frequency"),
    ),
    (
        {"SUMP", "SUMN", "SUMD"},
        ("range_strength", "区间位置与强弱", "Range position and strength"),
        ("price_change_intensity", "价格变化强度", "Price-change intensity"),
    ),
    (
        {"STD"},
        ("volatility", "波动", "Volatility"),
        ("price_level_dispersion", "价格水平离散度", "Price-level dispersion"),
    ),
    (
        {"CORR", "CORD", "WVMA"},
        ("price_volume", "量价", "Price-volume"),
        ("price_volume_relation", "价格—成交量关系", "Price-volume relationship"),
    ),
    (
        {"VMA", "VSTD"},
        ("volume", "成交量", "Volume"),
        ("volume_level_dispersion", "成交量水平与离散度", "Volume level and dispersion"),
    ),
    (
        {"VSUMP", "VSUMN", "VSUMD"},
        ("volume", "成交量", "Volume"),
        ("volume_change_intensity", "成交量变化强度", "Volume-change intensity"),
    ),
)

_MISUNDERSTANDINGS: dict[str, tuple[str, str]] = {
    "ROC": (
        "这里是历史价格除以当前价格，不是常见的当前/历史−1。",
        "This is historical price divided by current price, not the usual current/past minus one.",
    ),
    "BETA": (
        "这是价格对时间的滚动斜率，不是市场 Beta。",
        "This is a rolling price-on-time slope, not market beta.",
    ),
    "STD": (
        "这是价格水平标准差相对当前价格，不是收益率波动率。",
        "This is price-level standard deviation relative to current price, not return volatility.",
    ),
    "RANK": (
        "这是单资产的时序排名，不是横截面排名。",
        "This is a per-asset time-series rank, not a cross-sectional rank.",
    ),
    "VMA": (
        "这是历史均量相对当前成交量。",
        "This is historical mean volume relative to current volume.",
    ),
    "WVMA": (
        "这是 |收益|×成交量的变异系数，不是 VWAP。",
        "This is the coefficient of variation of |return|×volume, not VWAP.",
    ),
    "LOW": (
        "LOW0 是当前最低价相对收盘；滚动最低价属于 MIN 家族。",
        "LOW0 is current low relative to close; rolling lows belong to MIN.",
    ),
}


def research_taxonomy(definition: FactorDefinition) -> FactorResearchTaxonomy:
    family = definition.family_key
    if definition.namespace == "qlib_alpha158_no_vwap_v0_9_7":
        primary = ("other", "其他", "Other")
        sub = ("other", "其他", "Other")
        for families, candidate_primary, candidate_sub in _QLIB_TAXONOMY:
            if family in families:
                primary, sub = candidate_primary, candidate_sub
                break
    else:
        primary, sub = _non_qlib_taxonomy(definition)
    caveat = _MISUNDERSTANDINGS.get(family)
    if definition.definition_id == "context.vix_spy_annualized_variance_gap.w21":
        caveat = (
            "VIX先除以100再平方；SPY复权收盘价的21日对数收益平方均值乘252。单位为小数年化方差。VIX反映未来30个日历日，SPY使用过去21个交易日，期限与标的口径仍有差异，不等同于严格的方差风险溢价。VIX以参考序列vix存储，SPY通过证券索引v024:spy关联。",
            "Square VIX after dividing by 100; multiply the 21-session mean squared SPY adjusted-close log return by 252. Units are annualized decimal variance. Forward 30-calendar-day implied volatility and trailing 21-session ETF returns differ in horizon and underlying; this is not an exact variance risk premium. VIX uses reference series vix; SPY resolves through security key v024:spy.",
        )
    summary_zh = f"以{primary[1]}视角度量{definition.display_name}，输出用于日线中低频研究。"
    summary_en = f"Measures {definition.display_name} from a {primary[2].lower()} perspective for daily, low-to-medium-frequency research."
    payload = {
        "definition_id": definition.definition_id,
        "primary": primary,
        "sub": sub,
        "summary_zh": summary_zh,
        "summary_en": summary_en,
        "caveat": caveat,
    }
    return FactorResearchTaxonomy(
        primary_dimension_key=primary[0],
        primary_dimension_zh=primary[1],
        primary_dimension_en=primary[2],
        subdimension_key=sub[0],
        subdimension_zh=sub[1],
        subdimension_en=sub[2],
        research_summary_zh=summary_zh,
        research_summary_en=summary_en,
        caveats_zh=(caveat[0],) if caveat else (),
        caveats_en=(caveat[1],) if caveat else (),
        documentation_fingerprint=sha256_hexdigest(payload),
    )


def formula_display_document(definition: FactorDefinition) -> FormulaDisplayDocument:
    research_view = bound_research_view(definition)
    root = (
        research_view
        if definition.stored_terminal == "score" and research_view is not None
        else definition.raw_expression
    )
    formula = _render(root)
    raw_formula = _render(definition.raw_expression)
    research_view_formula = _render(research_view) if research_view is not None else None
    fields = sorted(
        {
            str(node.params["field_key"])
            for candidate_root in (definition.raw_expression, research_view)
            if candidate_root is not None
            for node in _walk(candidate_root)
            if node.op == "Field" and "field_key" in node.params
        }
    )
    legend = tuple(_field_symbol(item) for item in fields)
    parameters = tuple(
        FormulaParameter(name=key, value=str(value))
        for key, value in sorted(_parameters(root).items())
    )
    steps = _formula_steps(root)
    research_view_steps = _formula_steps(research_view) if research_view is not None else ()
    payload = {
        "compiler": "v0.24.factor_formula_display.v1",
        "expression_fingerprint": definition.expression_fingerprint,
        "stored_terminal": definition.stored_terminal,
        "formula_plain": formula,
        "raw_formula_plain": raw_formula,
        "research_view_formula_plain": research_view_formula,
        "legend": tuple(item.model_dump(mode="json") for item in legend),
        "parameters": tuple(item.model_dump(mode="json") for item in parameters),
        "steps": tuple(item.model_dump(mode="json") for item in steps),
        "research_view_steps": tuple(item.model_dump(mode="json") for item in research_view_steps),
    }
    return FormulaDisplayDocument(
        formula_plain=formula,
        raw_formula_plain=raw_formula,
        research_view_formula_plain=research_view_formula,
        stored_terminal=definition.stored_terminal,
        symbol_legend=legend,
        parameter_table=parameters,
        formula_steps=steps,
        research_view_steps=research_view_steps,
        display_fingerprint=sha256_hexdigest(payload),
    )


def bound_research_view(definition: FactorDefinition) -> ExpressionNode | None:
    """Bind the documented raw-factor placeholder to the exact raw AST.

    Score transforms are research views, not a replacement for the stored raw
    terminal.  Binding the placeholder here lets documentation and construction
    expose the complete raw -> view path without changing runtime materialization.
    """

    if definition.score_transform is None:
        return None

    def bind(node: ExpressionNode) -> ExpressionNode:
        if node.op == "Field" and node.params.get("field_key") == "raw_factor_value":
            return definition.raw_expression
        return node.model_copy(update={"args": tuple(bind(child) for child in node.args)})

    return bind(definition.score_transform)


def render_expression(node: ExpressionNode) -> str:
    """Compile one typed expression into deterministic, copyable notation."""

    return _render(node)


def _non_qlib_taxonomy(
    definition: FactorDefinition,
) -> tuple[tuple[str, str, str], tuple[str, str, str]]:
    text = f"{definition.family_key} {definition.definition_id}".lower()
    mappings = (
        (
            ("vol", "risk", "drawdown", "skew", "kurt"),
            ("risk", "风险与波动", "Risk and volatility"),
        ),
        (
            ("volume", "liquid", "turnover", "dollar"),
            ("liquidity", "流动性与交易活动", "Liquidity and activity"),
        ),
        (("reversal", "rsi", "oscillator"), ("reversal", "反转与振荡", "Reversal and oscillation")),
        (("rate", "yield", "spread"), ("rates", "利率与宏观", "Rates and macro")),
    )
    for needles, value in mappings:
        if any(needle in text for needle in needles):
            return value, (value[0], value[1], value[2])
    value = ("trend_momentum", "趋势与动量", "Trend and momentum")
    return value, value


def _render(node: ExpressionNode, parent_precedence: int = 0) -> str:
    op = node.op
    args = node.args
    if op == "Field":
        return _field_symbol(str(node.params.get("field_key", "field"))).symbol
    if op == "Constant":
        return str(node.params.get("value", "?"))
    binary = {
        "Add": (" + ", 1),
        "Sub": (" − ", 1),
        "Mul": (" × ", 2),
        "Div": (" / ", 2),
        "SafeDiv": (" / ", 2),
        "Pow": (" ^ ", 3),
        "Greater": (" max ", 1),
        "Less": (" min ", 1),
        "Gt": (" > ", 0),
        "Lt": (" < ", 0),
    }
    if op in binary and len(args) == 2:
        symbol, precedence = binary[op]
        value = f"{_render(args[0], precedence)}{symbol}{_render(args[1], precedence + (1 if op in {'Sub', 'Div', 'SafeDiv'} else 0))}"
        return f"({value})" if precedence < parent_precedence else value
    if op == "Neg" and len(args) == 1:
        return f"−{_render(args[0], 3)}"
    if op == "Abs" and len(args) == 1:
        return f"|{_render(args[0])}|"
    function_names = {
        "SessionRef": "Ref",
        "TsSum": "Sum",
        "TsMean": "Mean",
        "TsStd": "Std",
        "TsMax": "Max",
        "TsMin": "Min",
        "TsQuantile": "Quantile",
        "TsRank": "TsRank",
        "IdxMax": "IdxMax",
        "IdxMin": "IdxMin",
        "TsCorr": "Corr",
        "SimpleReturn": "Return",
        "LogReturn": "LogReturn",
        "Slope": "Slope",
        "Rsquare": "R²",
        "Residual": "Residual",
        "Log": "ln",
        "Sqrt": "√",
        "Clip": "Clip",
    }
    name = function_names.get(op, op)
    rendered_args = [_render(item) for item in args]
    parameter_values = [
        str(value) for key, value in sorted(node.params.items()) if key not in {"field_key"}
    ]
    joined = ", ".join((*rendered_args, *parameter_values))
    return f"√({joined})" if op == "Sqrt" else f"{name}({joined})"


def _field_symbol(field: str) -> FormulaSymbol:
    mapping = {
        "vix.close_reference": (
            "VIXₜ",
            "t 日VIX指数收盘值（年化百分数点）",
            "VIX closing index value in annualized percentage points",
        ),
        "SPY.close_adj": (
            "SPYₜ",
            "t 日SPY总收益复权收盘价",
            "SPY total-return adjusted closing price",
        ),
        "RSP.close_adj": (
            "RSPₜ",
            "t 日RSP总收益复权收盘价",
            "RSP total-return adjusted closing price",
        ),
        "close_adj": ("Cₜ", "t 日总收益复权收盘价", "total-return adjusted close"),
        "open_adj": ("Oₜ", "t 日总收益复权开盘价", "total-return adjusted open"),
        "high_adj": ("Hₜ", "t 日总收益复权最高价", "total-return adjusted high"),
        "low_adj": ("Lₜ", "t 日总收益复权最低价", "total-return adjusted low"),
        "close_provider_split_normalized": (
            "Cᵖₜ",
            "t 日 provider 拆股标准化收盘价",
            "provider split-normalized close",
        ),
        "volume_provider_split_normalized": (
            "Vᵖₜ",
            "t 日 provider 拆股标准化成交量",
            "provider split-normalized volume",
        ),
        "adjustment_factor": ("Aₜ", "t 日总收益复权因子", "total-return factor"),
    }
    symbol, zh, en = mapping.get(field, (field, field, field))
    return FormulaSymbol(symbol=symbol, meaning_zh=zh, meaning_en=en)


def _parameters(node: ExpressionNode) -> dict[str, object]:
    result: dict[str, object] = {}
    for item in _walk(node):
        for key, value in item.params.items():
            if key != "field_key":
                result.setdefault(key, value)
    return result


def _walk(node: ExpressionNode) -> Iterable[ExpressionNode]:
    yield node
    for child in node.args:
        yield from _walk(child)


def _walk_postorder(node: ExpressionNode) -> list[ExpressionNode]:
    return [child for arg in node.args for child in _walk_postorder(arg)] + [node]


def _deduplicate_nodes(nodes: Iterable[ExpressionNode]) -> tuple[ExpressionNode, ...]:
    seen: set[str] = set()
    result: list[ExpressionNode] = []
    for node in nodes:
        fingerprint = sha256_hexdigest(node.model_dump(mode="json"))
        if fingerprint not in seen:
            seen.add(fingerprint)
            result.append(node)
    return tuple(result)


def operator_explanation(operator: str, chinese: bool) -> str:
    zh = {
        "Field": "读取该节点标注的原始行情字段，作为后续计算的输入。",
        "Constant": "提供公式中固定不变的参数或尺度系数。",
        "Add": "把两个输入逐资产、逐交易日相加。",
        "Sub": "用第一个输入减去第二个输入，保留两者的差异。",
        "Mul": "把输入逐项相乘，常用于缩放、年化或组合两个量。",
        "Div": "用第一个输入逐项除以第二个输入，形成比例。",
        "SafeDiv": "计算比例；分母为零时按缺失值处理，避免无穷值。",
        "Greater": "逐项保留两个输入中的较大值。",
        "Less": "逐项保留两个输入中的较小值。",
        "Gt": "逐项判断第一个输入是否大于第二个输入。",
        "Lt": "逐项判断第一个输入是否小于第二个输入。",
        "Neg": "反转输入的正负方向，不改变相对幅度。",
        "Abs": "取绝对值，只保留变动幅度。",
        "Log": "取自然对数，压缩量级并把乘法关系转为加法关系。",
        "Sqrt": "取平方根，常用于把方差恢复为标准差尺度。",
        "Pow": "按指定幂次变换输入。",
        "Clip": "把极端值限制在指定上下界内。",
        "LogReturn": "计算当前值相对指定历史交易日的对数收益。",
        "SessionRef": "读取指定交易日之前的值。",
        "TsSum": "对每个资产在滚动窗口内求和。",
        "TsMean": "在只包含已完成交易日的窗口内求均值。",
        "TsStd": "在滚动窗口内计算标准差。",
        "TsMax": "保留滚动窗口内的最大值。",
        "TsMin": "保留滚动窗口内的最小值。",
        "TsQuantile": "计算滚动窗口内的指定分位数。",
        "TsRank": "计算当前值在自身滚动窗口中的时间序列排名。",
        "IdxMax": "返回滚动窗口最大值所在的位置。",
        "IdxMin": "返回滚动窗口最小值所在的位置。",
        "TsSkew": "计算滚动窗口分布的偏度。",
        "TsExcessKurt": "计算滚动窗口分布的超额峰度。",
        "TsCorr": "在成对有效观测上计算滚动相关。",
        "Slope": "对窗口内时间序号做线性回归并取斜率。",
        "Rsquare": "计算滚动线性趋势的决定系数。",
        "Residual": "保留滚动线性趋势回归的残差。",
        "SimpleReturn": "计算两个交易日价格之间的简单收益。",
        "CSRank": "在同一交易日的候选资产之间计算横截面排名。",
        "CSZScore": "在同一交易日按横截面均值和标准差进行标准化。",
        "SignedView": "按经济含义统一信号方向，使更高值代表更强信号。",
        "ThresholdState": "把连续数值与阈值比较，转换为可解释的状态。",
        "CrossEvent": "识别输入穿越阈值或另一序列的离散事件。",
        "EMAWithSMASeed": "以简单均值作为初始值，递推计算指数移动平均。",
        "WilderRSI": "按 Wilder 平滑方法比较上涨与下跌幅度并计算 RSI。",
        "MaximumDrawdown": "计算滚动窗口内从历史高点到随后低点的最大跌幅。",
        "ReferenceAssetJoin": "把独立参考资产序列按交易日显式连接到资产面板。",
        "RelativeLogReturn": "计算资产与参考序列在同一窗口内的对数收益差。",
        "PublicationLag": "按披露滞后移动数据，确保只使用当时已知信息。",
        "StalenessGate": "数据超过允许陈旧期时输出缺失，避免沿用过期信息。",
        "CrossSectionalDispersion": "计算同一交易日候选资产之间的横截面离散程度。",
        "MeanPairwiseCorr": "计算窗口内资产两两相关系数的平均值。",
        "SameMonthSeasonalAggregate": "聚合同一历月的历史观测，用于衡量季节性。",
        "CompletedWeekResample": "只使用已经结束的完整周，将日频输入聚合为周频。",
        "RollingMultivariateOLS": "在滚动窗口内估计多变量线性回归。",
        "NestedR2": "比较受限与非受限模型的拟合度，衡量新增解释信息。",
    }
    en = {
        "Field": "Read the labelled raw market field as an input to later steps.",
        "Constant": "Supply a fixed parameter or scaling coefficient used by the formula.",
        "Add": "Add the two inputs for each asset and session.",
        "Sub": "Subtract the second input from the first to retain their difference.",
        "Mul": "Multiply inputs elementwise, commonly for scaling, annualisation, or composition.",
        "Div": "Divide the first input by the second to form a ratio.",
        "SafeDiv": "Form a ratio while treating a zero denominator as missing.",
        "Greater": "Retain the larger of the two inputs elementwise.",
        "Less": "Retain the smaller of the two inputs elementwise.",
        "Gt": "Test whether the first input is greater than the second elementwise.",
        "Lt": "Test whether the first input is less than the second elementwise.",
        "Neg": "Reverse the sign of the input without changing its magnitude.",
        "Abs": "Take absolute value and retain magnitude only.",
        "Log": "Take natural logarithm to compress scale and linearise multiplicative relations.",
        "Sqrt": "Take square root, often restoring standard-deviation units from variance.",
        "Pow": "Raise the input to the specified power.",
        "Clip": "Limit extreme values to the specified lower and upper bounds.",
        "LogReturn": "Calculate log return from the specified prior session to the current value.",
        "SessionRef": "Read the value at a specified prior session.",
        "TsSum": "Sum each asset's observations over the rolling window.",
        "TsMean": "Take the mean over completed sessions in the rolling window.",
        "TsStd": "Calculate standard deviation over the rolling window.",
        "TsMax": "Retain the maximum value in the rolling window.",
        "TsMin": "Retain the minimum value in the rolling window.",
        "TsQuantile": "Calculate the requested quantile in the rolling window.",
        "TsRank": "Rank the current value within its own rolling history.",
        "IdxMax": "Return the position of the rolling-window maximum.",
        "IdxMin": "Return the position of the rolling-window minimum.",
        "TsSkew": "Calculate rolling distribution skewness.",
        "TsExcessKurt": "Calculate rolling distribution excess kurtosis.",
        "TsCorr": "Calculate rolling correlation on pairwise-valid observations.",
        "Slope": "Regress values on the window time index and retain the slope.",
        "Rsquare": "Calculate the rolling linear-trend coefficient of determination.",
        "Residual": "Retain the residual from the rolling linear-trend regression.",
        "SimpleReturn": "Calculate simple return between two session prices.",
        "CSRank": "Rank candidate assets cross-sectionally on the same session.",
        "CSZScore": "Standardise the same-session cross-section by its mean and standard deviation.",
        "SignedView": "Align economic direction so a higher value consistently means a stronger signal.",
        "ThresholdState": "Compare a continuous value with a threshold and emit an interpretable state.",
        "CrossEvent": "Identify a discrete crossing of a threshold or another series.",
        "EMAWithSMASeed": "Seed with a simple average and recursively calculate an exponential moving average.",
        "WilderRSI": "Compare Wilder-smoothed gains and losses to calculate RSI.",
        "MaximumDrawdown": "Calculate the largest peak-to-trough loss in the rolling window.",
        "ReferenceAssetJoin": "Explicitly join an independent reference series to the asset panel by session.",
        "RelativeLogReturn": "Subtract reference log return from asset log return over the same window.",
        "PublicationLag": "Shift published data so only information known at the time is used.",
        "StalenessGate": "Return missing when information is older than its allowed age.",
        "CrossSectionalDispersion": "Measure dispersion across candidate assets on the same session.",
        "MeanPairwiseCorr": "Average pairwise asset correlations over the window.",
        "SameMonthSeasonalAggregate": "Aggregate historical observations from the same calendar month.",
        "CompletedWeekResample": "Aggregate daily inputs into completed weeks only.",
        "RollingMultivariateOLS": "Estimate a multivariate linear regression over each rolling window.",
        "NestedR2": "Compare restricted and unrestricted model fit to measure added explanation.",
    }
    return (zh if chinese else en).get(
        operator,
        f"{'应用算子' if chinese else 'Apply operator'} {operator}。"
        if chinese
        else f"Apply operator {operator}.",
    )


def _formula_steps(root: ExpressionNode) -> tuple[FormulaStep, ...]:
    # Arithmetic nodes stay available in the exact graph.  The compact formula
    # summary keeps them only when they are the terminal operation, so common
    # ratios and sign transforms are never hidden entirely.
    meaningful = [
        node
        for node in _walk_postorder(root)
        if node.op not in {"Field", "Constant", "Add", "Sub", "Mul", "Div", "SafeDiv", "Neg"}
    ]
    if root not in meaningful:
        meaningful.append(root)
    return tuple(
        FormulaStep(
            ordinal=index,
            operator_key=node.op,
            formula_plain=_render(node),
            explanation_zh=operator_explanation(node.op, True),
            explanation_en=operator_explanation(node.op, False),
        )
        for index, node in enumerate(_deduplicate_nodes(meaningful), start=1)
    )
