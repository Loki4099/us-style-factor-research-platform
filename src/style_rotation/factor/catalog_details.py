"""Formula-backed bilingual details; availability evidence stays outside the static catalog."""

from __future__ import annotations

from style_rotation.core.contract_types import StrictModel
from style_rotation.factor.catalog_contract import CatalogLabel, FactorCatalogEntry
from style_rotation.factor.documentation import research_taxonomy
from style_rotation.factor.input import definition_requires_full_history
from style_rotation.factor.library_contracts import FactorRegistry
from style_rotation.factor.series import factor_dependency_roles


class FactorCatalogDetail(StrictModel):
    entry: FactorCatalogEntry
    formula: str
    formula_fingerprint: str
    unit: str
    required_history_sessions: int
    input_history_sessions: int
    full_history_required: bool
    dependency_roles: tuple[str, ...]
    source_identity: str
    source_urls: tuple[str, ...]
    notes: tuple[CatalogLabel, ...]
    same_expression_factor_ids: tuple[str, ...]


def factor_catalog_detail(registry: FactorRegistry, factor_id: str) -> FactorCatalogDetail:
    if registry.catalog is None:
        raise ValueError("factor_owned_catalog_required")
    entry = next((e for e in registry.catalog.entries if e.factor_id == factor_id), None)
    if entry is None:
        raise LookupError(f"unknown_catalog_factor:{factor_id}")
    definitions = {d.definition_id: d for d in registry.definitions}
    definition = definitions[entry.formula_definition_id]
    notes = [
        CatalogLabel(
            zh="窗口按原生交易日历计算；预热、数据质量和决策时点可用性需另行核验。",
            en=(
                "Windows use native trading sessions; warm-up, data quality and de"
                "cision-time availability require separate validation."
            ),
        )
    ]
    if entry.output == "market_series":
        notes.append(
            CatalogLabel(
                zh="固定市场参考序列；先按可用时间对齐，再用于择时或广播到资产模型。",
                en=(
                    "Fixed market reference series; align by availability before timin"
                    "g or model broadcast."
                ),
            )
        )
    if entry.collection == "qlib_alpha158":
        notes.append(registry.catalog.qlib_disclosure)
    if any(i.field_key == "vix.close_reference" for i in entry.inputs):
        notes.append(
            CatalogLabel(
                zh="VIX来自标普500期权隐含波动率，单位为年化百分数点；不是个股历史波动率，也不是VIX期货价格。官方历史快照不等于历史时点版本数据。",
                en=(
                    "VIX is S&P 500 options-implied annualized volatility in percentag"
                    "e points, not single-stock realized volatility or a futures price"
                    ". Historical snapshots are not vendor vintages."
                ),
            )
        )
    if factor_id == "context.VIX_RV21_VARIANCE_GAP":
        notes.append(
            CatalogLabel(
                zh="历史公式保留原值：VIX百分数点的21日均值平方减去小数对数收益平方和，单位及期限不一致，不应解释为标准方差风险溢价。",
                en=(
                    "Historical formula retains squared mean VIX points minus summed d"
                    "ecimal log-return squares; units and horizons differ. Do not inte"
                    "rpret as a standard variance risk premium."
                ),
            )
        )
    if factor_id == "context.vix_spy_annualized_variance_gap.w21":
        taxonomy = research_taxonomy(definition)
        notes.extend(
            CatalogLabel(zh=zh, en=en)
            for zh, en in zip(taxonomy.caveats_zh, taxonomy.caveats_en, strict=True)
        )
    same = tuple(
        sorted(
            e.factor_id
            for e in registry.catalog.entries
            if e.factor_id != factor_id
            and e.inputs == entry.inputs
            and e.native_universe_key == entry.native_universe_key
            and e.output == entry.output
            and definitions[e.formula_definition_id].expression_fingerprint
            == definition.expression_fingerprint
        )
    )
    if same:
        notes.append(
            CatalogLabel(
                zh="存在同表达式、同绑定条目；保留历史身份，不重复计为新公式。",
                en=(
                    "Other entries share the expression and binding; historical IDs re"
                    "main, without counting them as new formulas."
                ),
            )
        )
    provenance = {p.provenance_id: p for p in registry.provenance_sources}
    urls = tuple(
        sorted(
            {
                p.upstream_url
                for key in (definition.source_identity, *definition.evidence_source)
                if (p := provenance[key]).upstream_url
            }
        )
    )
    return FactorCatalogDetail(
        entry=entry,
        formula=definition.source_formula,
        formula_fingerprint=definition.expression_fingerprint,
        unit=definition.raw_expression.unit,
        required_history_sessions=definition.history.required_history_sessions,
        input_history_sessions=definition.history.input_history_sessions,
        full_history_required=definition_requires_full_history(registry, definition),
        dependency_roles=factor_dependency_roles(registry, definition),
        source_identity=definition.source_identity,
        source_urls=urls,
        notes=tuple(notes),
        same_expression_factor_ids=same,
    )
