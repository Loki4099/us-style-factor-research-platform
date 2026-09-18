from __future__ import annotations

from collections import Counter, defaultdict
from typing import Literal

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.documentation import (
    FactorResearchTaxonomy,
    FormulaDisplayDocument,
    bound_research_view,
    formula_display_document,
    operator_explanation,
    render_expression,
    research_taxonomy,
)
from style_rotation.factor.feature_packs import (
    AssetType,
    CompiledFeaturePackSelection,
    build_feature_packs,
    compile_feature_pack_selection,
)
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import (
    DefinitionStatus,
    ExpressionNode,
    FactorDefinition,
    FactorRegistry,
    FeaturePack,
    HistoryContract,
    OperatorSpec,
    StrictModel,
)

Namespace = Literal["core", "qlib_alpha158_no_vwap_v0_9_7", "xs", "context"]
FactorScope = Literal["asset", "context"]


def _selectable_definition(manifest: FactorRegistry, definition_id: str) -> bool:
    return manifest.catalog is None or any(
        e.formula_definition_id == definition_id and e.visibility == "selectable"
        for e in manifest.catalog.entries
    )


class FactorDefinitionSummary(StrictModel):
    definition_id: str
    display_name: str
    namespace: Namespace
    family_key: str
    applicable_asset_types: tuple[str, ...]
    entity_axis: str
    numeric_contract: str
    known_at: str
    required_history_sessions: int
    research_status: str
    direction: str
    pack_keys: tuple[str, ...]
    expression_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    definition_kind: Literal["asset_factor", "market_context"]
    taxonomy: FactorResearchTaxonomy


class FactorLibraryPage(StrictModel):
    catalog_version: Literal["0.24.0"] = "0.24.0"
    total_count: int
    offset: int
    limit: int
    items: tuple[FactorDefinitionSummary, ...]
    library_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FactorSelectionResolveRequest(StrictModel):
    asset_type: AssetType
    definition_ids: tuple[str, ...] = Field(max_length=256)

    @model_validator(mode="after")
    def validate_unique_definition_ids(self) -> FactorSelectionResolveRequest:
        if len(set(self.definition_ids)) != len(self.definition_ids):
            raise ValueError("Factor selection definition ids must be unique")
        return self


class FactorSelectionResolution(StrictModel):
    catalog_version: Literal["0.24.0"] = "0.24.0"
    asset_type: AssetType
    requested_definition_ids: tuple[str, ...]
    items: tuple[FactorDefinitionSummary, ...]
    missing_definition_ids: tuple[str, ...]
    library_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FeaturePackCatalog(StrictModel):
    catalog_version: Literal["0.24.0"] = "0.24.0"
    asset_type: AssetType
    packs: tuple[FeaturePack, ...]
    catalog_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FeaturePackCompileRequest(StrictModel):
    asset_type: AssetType
    pack_keys: tuple[str, ...] = ()
    explicit_definition_ids: tuple[str, ...] = ()
    broadcast_context: bool = False
    defense_dependency_definition_ids: tuple[str, ...] = ()
    interaction_pairs: tuple[tuple[str, str], ...] = ()
    interaction_source_mode: Literal["append", "interaction_only"] = "append"


class FactorLibraryFacets(StrictModel):
    catalog_version: Literal["0.24.0"] = "0.24.0"
    asset_type: AssetType | None
    scope_counts: dict[str, int]
    namespace_counts: dict[str, int]
    family_counts: dict[str, int]
    primary_dimension_counts: dict[str, int]
    subdimension_counts: dict[str, int]
    pack_counts: dict[str, int]
    operator_count: int


class FactorDefinitionDetail(StrictModel):
    catalog_version: Literal["0.24.0"] = "0.24.0"
    definition_id: str
    display_name: str
    definition_kind: Literal["asset_factor", "market_context"]
    namespace: Namespace
    family_key: str
    entity_axis: str
    numeric_contract: str
    applicable_asset_types: tuple[str, ...]
    raw_expression: ExpressionNode
    score_transform: ExpressionNode | None
    stored_terminal: str
    direction: str
    known_at: str
    history: HistoryContract
    status: DefinitionStatus
    evidence_source: tuple[str, ...]
    source_formula: str
    source_identity: str
    expression_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    value_equivalence: str
    pack_keys: tuple[str, ...]
    operators: tuple[OperatorSpec, ...]
    taxonomy: FactorResearchTaxonomy
    formula_display: FormulaDisplayDocument


class OperatorCatalog(StrictModel):
    catalog_version: Literal["0.24.0"] = "0.24.0"
    total_count: int
    items: tuple[OperatorSpec, ...]
    catalog_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class ConstructionNode(StrictModel):
    node_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    expression_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    operator_key: str
    role: Literal["input", "intermediate", "terminal"]
    root_roles: tuple[Literal["raw", "research_view", "stored_terminal"], ...] = ()
    depth: int
    formula_plain: str
    explanation_zh: str
    explanation_en: str
    dtype: str
    axis: str
    unit: str
    known_at: str
    operator_semantic_version: int
    parameters: dict[str, object]
    meaningful: bool
    diagnostic_eligible: bool
    diagnostic_types: tuple[Literal["distribution", "rank_ic", "event_return"], ...]


class ConstructionEdge(StrictModel):
    parent_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    child_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    ordinal: int


class FactorConstructionGraph(StrictModel):
    definition_id: str
    contract_version: Literal["v0.24.factor_construction_graph.v1"] = (
        "v0.24.factor_construction_graph.v1"
    )
    root_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    raw_root_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    research_view_root_fingerprint: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    stored_terminal_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    stored_terminal: Literal["raw", "score"]
    research_view_binding: Literal["raw_factor_value_binds_raw_root"] | None = None
    nodes: tuple[ConstructionNode, ...]
    edges: tuple[ConstructionEdge, ...]
    graph_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FactorClosurePreviewRequest(StrictModel):
    asset_type: AssetType
    pack_keys: tuple[str, ...] = ()
    explicit_asset_definition_ids: tuple[str, ...] = ()
    context_definition_ids: tuple[str, ...] = ()
    broadcast_context: bool = False


class FactorClosurePreview(StrictModel):
    ordered_asset_definition_ids: tuple[str, ...]
    ordered_context_definition_ids: tuple[str, ...]
    ordered_model_definition_ids: tuple[str, ...]
    operator_keys: tuple[str, ...]
    raw_input_keys: tuple[str, ...]
    reference_input_keys: tuple[str, ...]
    shared_expression_fingerprints: tuple[str, ...]
    maximum_required_history_sessions: int
    effective_start_estimate: str
    blockers: tuple[str, ...]
    selection_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    closure_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


def factor_library_page(
    *,
    asset_type: AssetType | None = None,
    namespace: Namespace | None = None,
    scope: FactorScope = "asset",
    search: str = "",
    offset: int = 0,
    limit: int = 50,
) -> FactorLibraryPage:
    if offset < 0:
        raise ValueError("offset must be non-negative")
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    manifest = load_factor_registry()
    pack_membership: dict[str, list[str]] = defaultdict(list)
    for pack in build_feature_packs():
        for definition_id in pack.ordered_definition_ids:
            pack_membership[definition_id].append(pack.pack_key)
    query = search.strip().casefold()
    definitions = tuple(
        item
        for item in manifest.definitions
        if _selectable_definition(manifest, item.definition_id)
        and (namespace is None or item.namespace == namespace)
        and ((scope == "context") == (item.namespace == "context"))
        and (scope == "context" or asset_type is None or asset_type in item.applicable_asset_types)
        and (not query or _definition_matches_query(item, query))
    )
    items = tuple(
        _factor_summary(item, pack_membership)
        for item in definitions[offset : offset + limit]
    )
    return FactorLibraryPage(
        total_count=len(definitions),
        offset=offset,
        limit=limit,
        items=items,
        library_fingerprint=sha256_hexdigest(
            {
                "catalog_version": manifest.contract_version,
                "definition_ids": tuple(item.definition_id for item in manifest.definitions),
                "expression_fingerprints": tuple(
                    item.expression_fingerprint for item in manifest.definitions
                ),
                "documentation_fingerprints": tuple(
                    research_taxonomy(item).documentation_fingerprint
                    for item in manifest.definitions
                ),
            }
        ),
    )


def resolve_factor_selection(
    request: FactorSelectionResolveRequest,
) -> FactorSelectionResolution:
    """Resolve only selected summaries without loading the full Factor catalog."""

    manifest = load_factor_registry()
    definitions = {item.definition_id: item for item in manifest.definitions}
    pack_membership: dict[str, list[str]] = defaultdict(list)
    for pack in build_feature_packs():
        for definition_id in pack.ordered_definition_ids:
            pack_membership[definition_id].append(pack.pack_key)
    resolved: list[FactorDefinitionSummary] = []
    missing: list[str] = []
    for definition_id in request.definition_ids:
        item = definitions.get(definition_id)
        if item is None or (
            item.namespace != "context"
            and request.asset_type not in item.applicable_asset_types
        ):
            missing.append(definition_id)
            continue
        resolved.append(_factor_summary(item, pack_membership))
    return FactorSelectionResolution(
        asset_type=request.asset_type,
        requested_definition_ids=request.definition_ids,
        items=tuple(resolved),
        missing_definition_ids=tuple(missing),
        library_fingerprint=sha256_hexdigest(
            {
                "catalog_version": manifest.contract_version,
                "definition_ids": tuple(item.definition_id for item in manifest.definitions),
                "expression_fingerprints": tuple(
                    item.expression_fingerprint for item in manifest.definitions
                ),
                "documentation_fingerprints": tuple(
                    research_taxonomy(item).documentation_fingerprint
                    for item in manifest.definitions
                ),
            }
        ),
    )


def _factor_summary(
    item: FactorDefinition,
    pack_membership: dict[str, list[str]],
) -> FactorDefinitionSummary:
    return FactorDefinitionSummary(
        definition_id=item.definition_id,
        display_name=item.display_name,
        namespace=item.namespace,
        family_key=item.family_key,
        applicable_asset_types=item.applicable_asset_types,
        entity_axis=item.entity_axis,
        numeric_contract=item.numeric_contract,
        known_at=item.known_at,
        required_history_sessions=item.history.required_history_sessions,
        research_status=item.status.research_status,
        direction=item.direction,
        pack_keys=tuple(pack_membership[item.definition_id]),
        expression_fingerprint=item.expression_fingerprint,
        definition_kind=("market_context" if item.namespace == "context" else "asset_factor"),
        taxonomy=research_taxonomy(item),
    )


def feature_pack_catalog(asset_type: AssetType) -> FeaturePackCatalog:
    packs = tuple(
        pack for pack in build_feature_packs() if asset_type in pack.applicable_asset_types
    )
    return FeaturePackCatalog(
        asset_type=asset_type,
        packs=packs,
        catalog_fingerprint=sha256_hexdigest(
            {
                "asset_type": asset_type,
                "packs": tuple(pack.pack_fingerprint for pack in packs),
            }
        ),
    )


def compile_feature_pack_request(
    request: FeaturePackCompileRequest,
) -> CompiledFeaturePackSelection:
    return compile_feature_pack_selection(
        request.pack_keys,
        asset_type=request.asset_type,
        explicit_definition_ids=request.explicit_definition_ids,
        broadcast_context=request.broadcast_context,
        defense_dependency_definition_ids=request.defense_dependency_definition_ids,
        interaction_pairs=request.interaction_pairs,
        interaction_source_mode=request.interaction_source_mode,
    )


def factor_library_facets(*, asset_type: AssetType | None = None) -> FactorLibraryFacets:
    manifest = load_factor_registry()
    visible = tuple(
        item
        for item in manifest.definitions
        if _selectable_definition(manifest, item.definition_id)
        and (
            item.namespace == "context"
            or asset_type is None
            or asset_type in item.applicable_asset_types
        )
    )
    packs = tuple(
        pack
        for pack in build_feature_packs()
        if asset_type is None or asset_type in pack.applicable_asset_types
    )
    return FactorLibraryFacets(
        asset_type=asset_type,
        scope_counts=dict(
            Counter("context" if item.namespace == "context" else "asset" for item in visible)
        ),
        namespace_counts=dict(Counter(item.namespace for item in visible)),
        family_counts=dict(Counter(item.family_key for item in visible)),
        primary_dimension_counts=dict(
            Counter(research_taxonomy(item).primary_dimension_key for item in visible)
        ),
        subdimension_counts=dict(
            Counter(research_taxonomy(item).subdimension_key for item in visible)
        ),
        pack_counts={item.pack_key: len(item.ordered_definition_ids) for item in packs},
        operator_count=len(manifest.operator_registry),
    )


def factor_definition_detail(definition_id: str) -> FactorDefinitionDetail:
    manifest = load_factor_registry()
    definitions = {item.definition_id: item for item in manifest.definitions}
    definition = definitions.get(definition_id)
    if definition is None:
        raise LookupError(f"unknown factor definition: {definition_id}")
    pack_keys = tuple(
        pack.pack_key
        for pack in build_feature_packs()
        if definition_id in pack.ordered_definition_ids
    )
    used_operators = {
        node.op
        for root in (definition.raw_expression, definition.score_transform)
        if root is not None
        for node in _walk_expression(root)
    }
    return FactorDefinitionDetail(
        definition_id=definition.definition_id,
        display_name=definition.display_name,
        definition_kind=("market_context" if definition.namespace == "context" else "asset_factor"),
        namespace=definition.namespace,
        family_key=definition.family_key,
        entity_axis=definition.entity_axis,
        numeric_contract=definition.numeric_contract,
        applicable_asset_types=definition.applicable_asset_types,
        raw_expression=definition.raw_expression,
        score_transform=definition.score_transform,
        stored_terminal=definition.stored_terminal,
        direction=definition.direction,
        known_at=definition.known_at,
        history=definition.history,
        status=definition.status,
        evidence_source=definition.evidence_source,
        source_formula=definition.source_formula,
        source_identity=definition.source_identity,
        expression_fingerprint=definition.expression_fingerprint,
        value_equivalence=definition.value_equivalence,
        pack_keys=pack_keys,
        operators=tuple(
            item for item in manifest.operator_registry if item.operator_key in used_operators
        ),
        taxonomy=research_taxonomy(definition),
        formula_display=formula_display_document(definition),
    )


def _definition_matches_query(item: FactorDefinition, query: str) -> bool:
    taxonomy = research_taxonomy(item)
    formula = formula_display_document(item)
    searchable = (
        item.definition_id,
        item.display_name,
        item.family_key,
        item.source_formula,
        formula.formula_plain,
        taxonomy.primary_dimension_zh,
        taxonomy.primary_dimension_en,
        taxonomy.subdimension_zh,
        taxonomy.subdimension_en,
        taxonomy.research_summary_zh,
        taxonomy.research_summary_en,
        *taxonomy.caveats_zh,
        *taxonomy.caveats_en,
        *(node.op for node in _walk_expression(item.raw_expression)),
        *_SEARCH_ALIASES.get(item.definition_id, ()),
    )
    return any(query in str(value).casefold() for value in searchable)


_SEARCH_ALIASES: dict[str, tuple[str, ...]] = {
    "xs.XS003_MOM_12_7": ("12-7mom", "12-7 mom", "mom12_7", "mom12-7"),
    "context.RSP_SPY_REL_LOGRET_63": (
        "rsp/spy", "esp/spy", "rsp spy", "rsp-spy", "mkt_breadth_rsp63",
    ),
    "context.MKT_LOG_RV21": (
        "mkt log rv21",
        "market log volatility 21",
        "spy log realized volatility",
    ),
}


def operator_catalog() -> OperatorCatalog:
    manifest = load_factor_registry()
    return OperatorCatalog(
        total_count=len(manifest.operator_registry),
        items=manifest.operator_registry,
        catalog_fingerprint=sha256_hexdigest(
            tuple(item.model_dump(mode="json") for item in manifest.operator_registry)
        ),
    )


def operator_detail(operator_key: str) -> OperatorSpec:
    for item in load_factor_registry().operator_registry:
        if item.operator_key == operator_key:
            return item
    raise LookupError(f"unknown factor operator: {operator_key}")


def _build_factor_construction_graph(definition_id: str) -> FactorConstructionGraph:
    manifest = load_factor_registry()
    definition = next(
        (item for item in manifest.definitions if item.definition_id == definition_id),
        None,
    )
    if definition is None:
        raise LookupError(f"unknown factor definition: {definition_id}")
    research_view = bound_research_view(definition)
    operator_specs = {item.operator_key: item for item in manifest.operator_registry}
    nodes_by_fingerprint: dict[str, ConstructionNode] = {}
    edges_by_key: dict[tuple[str, str, int], ConstructionEdge] = {}
    semantic_cache: dict[str, str] = {}

    def semantic_fingerprint(node: ExpressionNode) -> str:
        expression_fingerprint = sha256_hexdigest(node.model_dump(mode="json"))
        cached = semantic_cache.get(expression_fingerprint)
        if cached is not None:
            return cached
        spec = operator_specs[node.op]
        fingerprint = sha256_hexdigest(
            {
                "contract": "v0.24.semantic_construction_node.v1",
                "operator_key": node.op,
                "operator_semantic_version": spec.semantic_version,
                "dtype": node.dtype,
                "axis": node.axis,
                "unit": node.unit,
                "known_at": definition.known_at,
                "parameters": node.params,
                "ordered_input_semantics": tuple(
                    semantic_fingerprint(child) for child in node.args
                ),
            }
        )
        semantic_cache[expression_fingerprint] = fingerprint
        return fingerprint

    def visit(node: ExpressionNode, depth: int) -> str:
        expression_fingerprint = sha256_hexdigest(node.model_dump(mode="json"))
        fingerprint = semantic_fingerprint(node)
        spec = operator_specs[node.op]
        role: Literal["input", "intermediate", "terminal"] = (
            "input" if node.op in {"Field", "Constant"} else "intermediate"
        )
        diagnostic_types: tuple[
            Literal["distribution", "rank_ic", "event_return"], ...
        ] = ()
        if node.axis == "security_panel" and node.op != "Constant":
            diagnostic_types = (
                ("event_return",)
                if node.dtype in {"boolean", "event"}
                else ("distribution", "rank_ic")
            )
        meaningful = node.op not in {
            "Constant",
            "Add",
            "Sub",
            "Mul",
            "Div",
            "SafeDiv",
            "Neg",
        }
        existing = nodes_by_fingerprint.get(fingerprint)
        candidate = ConstructionNode(
            node_fingerprint=fingerprint,
            expression_fingerprint=expression_fingerprint,
            operator_key=node.op,
            role=role,
            depth=depth,
            formula_plain=render_expression(node),
            explanation_zh=operator_explanation(node.op, True),
            explanation_en=operator_explanation(node.op, False),
            dtype=node.dtype,
            axis=node.axis,
            unit=node.unit,
            known_at=definition.known_at,
            operator_semantic_version=spec.semantic_version,
            parameters=dict(node.params),
            meaningful=meaningful,
            diagnostic_eligible=bool(diagnostic_types),
            diagnostic_types=diagnostic_types,
        )
        if existing is None or candidate.depth < existing.depth:
            nodes_by_fingerprint[fingerprint] = candidate
        for ordinal, child in enumerate(node.args):
            child_fingerprint = visit(child, depth + 1)
            edge = ConstructionEdge(
                parent_fingerprint=fingerprint,
                child_fingerprint=child_fingerprint,
                ordinal=ordinal,
            )
            edges_by_key[(fingerprint, child_fingerprint, ordinal)] = edge
        return fingerprint

    raw_root_fingerprint = visit(definition.raw_expression, 0)
    research_view_root_fingerprint = (
        visit(research_view, 0) if research_view is not None else None
    )
    stored_terminal_fingerprint = (
        research_view_root_fingerprint
        if definition.stored_terminal == "score"
        and research_view_root_fingerprint is not None
        else raw_root_fingerprint
    )
    root_roles: dict[str, list[Literal["raw", "research_view", "stored_terminal"]]] = {
        raw_root_fingerprint: ["raw"]
    }
    if research_view_root_fingerprint is not None:
        root_roles.setdefault(research_view_root_fingerprint, []).append("research_view")
    root_roles.setdefault(stored_terminal_fingerprint, []).append("stored_terminal")
    for fingerprint, roles in root_roles.items():
        node = nodes_by_fingerprint[fingerprint]
        nodes_by_fingerprint[fingerprint] = node.model_copy(
            update={
                "root_roles": tuple(dict.fromkeys(roles)),
                "role": "terminal" if "stored_terminal" in roles else node.role,
                "meaningful": True,
            }
        )
    nodes = tuple(
        sorted(
            nodes_by_fingerprint.values(),
            key=lambda item: (
                0 if "stored_terminal" in item.root_roles else 1,
                item.depth,
                item.node_fingerprint,
            ),
        )
    )
    ordered_edges = tuple(
        sorted(
            edges_by_key.values(),
            key=lambda item: (item.parent_fingerprint, item.ordinal, item.child_fingerprint),
        )
    )
    return FactorConstructionGraph(
        definition_id=definition_id,
        root_fingerprint=stored_terminal_fingerprint,
        raw_root_fingerprint=raw_root_fingerprint,
        research_view_root_fingerprint=research_view_root_fingerprint,
        stored_terminal_fingerprint=stored_terminal_fingerprint,
        stored_terminal=definition.stored_terminal,
        research_view_binding=(
            "raw_factor_value_binds_raw_root"
            if definition.score_transform is not None
            else None
        ),
        nodes=nodes,
        edges=ordered_edges,
        graph_fingerprint=sha256_hexdigest(
            {
                "contract": "v0.24.factor_construction_graph.v1",
                "definition_id": definition_id,
                "raw_root": raw_root_fingerprint,
                "research_view_root": research_view_root_fingerprint,
                "stored_terminal": stored_terminal_fingerprint,
                "stored_terminal_kind": definition.stored_terminal,
                "nodes": tuple(item.model_dump(mode="json") for item in nodes),
                "edges": tuple(item.model_dump(mode="json") for item in ordered_edges),
            }
        ),
    )


def factor_construction_graph(definition_id: str) -> FactorConstructionGraph:
    """Return the graph through the shared construction index.

    Keeping this public function makes the construction index
    the sole resolver used by HTTP, materialization and diagnostic callers.
    """
    from style_rotation.factor.construction_index import construction_entry

    return construction_entry(definition_id).graph


def factor_closure_preview(request: FactorClosurePreviewRequest) -> FactorClosurePreview:
    explicit = request.explicit_asset_definition_ids + request.context_definition_ids
    selection = compile_feature_pack_selection(
        request.pack_keys,
        asset_type=request.asset_type,
        explicit_definition_ids=explicit,
        broadcast_context=request.broadcast_context,
    )
    manifest = load_factor_registry()
    definitions = {item.definition_id: item for item in manifest.definitions}
    ordered = selection.ordered_definition_ids
    asset_ids = tuple(key for key in ordered if definitions[key].namespace != "context")
    context_ids = tuple(key for key in ordered if definitions[key].namespace == "context")
    nodes = tuple(
        node
        for key in ordered
        for root in (definitions[key].raw_expression, definitions[key].score_transform)
        if root is not None
        for node in _walk_expression(root)
    )
    node_fingerprints = tuple(sha256_hexdigest(node.model_dump(mode="json")) for node in nodes)
    shared = tuple(sorted(key for key, count in Counter(node_fingerprints).items() if count > 1))
    raw_inputs = tuple(
        sorted(
            {
                str(node.params["field_key"])
                for node in nodes
                if node.op == "Field"
                and "field_key" in node.params
                and node.axis == "security_panel"
            }
        )
    )
    reference_inputs = tuple(
        sorted(
            {
                str(node.params["field_key"])
                for node in nodes
                if node.op == "Field"
                and "field_key" in node.params
                and node.axis != "security_panel"
            }
        )
    )
    maximum_history = max(
        (definitions[key].history.required_history_sessions for key in ordered),
        default=0,
    )
    effective_start = "requires_bound_asset_pool_release"
    blockers = ("context_requires_asset_factor",) if context_ids and not asset_ids else ()
    closure_document = {
        "selection_fingerprint": selection.selection_fingerprint,
        "operators": tuple(sorted({node.op for node in nodes})),
        "raw_inputs": raw_inputs,
        "reference_inputs": reference_inputs,
        "shared": shared,
        "maximum_history": maximum_history,
        "effective_start": effective_start,
    }
    return FactorClosurePreview(
        ordered_asset_definition_ids=asset_ids,
        ordered_context_definition_ids=context_ids,
        ordered_model_definition_ids=ordered,
        operator_keys=tuple(sorted({node.op for node in nodes})),
        raw_input_keys=raw_inputs,
        reference_input_keys=reference_inputs,
        shared_expression_fingerprints=shared,
        maximum_required_history_sessions=maximum_history,
        effective_start_estimate=effective_start,
        blockers=blockers,
        selection_fingerprint=selection.selection_fingerprint,
        closure_fingerprint=sha256_hexdigest(closure_document),
    )


def _walk_expression(node: ExpressionNode) -> tuple[ExpressionNode, ...]:
    return (node, *(child for arg in node.args for child in _walk_expression(arg)))
