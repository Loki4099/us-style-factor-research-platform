from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Literal

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.documentation import bound_research_view
from style_rotation.factor.library_api import (
    FactorConstructionGraph,
    _build_factor_construction_graph,
)
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import ExpressionNode, FactorDefinition

DIAGNOSTIC_CHECKPOINT_FINGERPRINT = sha256_hexdigest(
    {
        "algorithm": "diagnostic_node_selection",
        "algorithm_revision": 1,
        "automatic_terminal": ("stored_terminal", "diagnostic_eligible"),
        "automatic_intermediate": ("diagnostic_eligible", "meaningful"),
        "full_path": ("diagnostic_eligible",),
    }
)


def select_diagnostic_nodes(
    graph: FactorConstructionGraph,
    *,
    mode: Literal["automatic", "full_path"],
    maximum_intermediate_nodes: int,
) -> tuple[str, ...]:
    """Select sidecar nodes without binding operational limits into graph identity."""

    if maximum_intermediate_nodes < 0:
        raise ValueError("maximum intermediate diagnostic nodes cannot be negative")
    eligible = tuple(
        node.node_fingerprint
        for node in graph.nodes
        if node.diagnostic_eligible and node.meaningful
    )
    if mode == "full_path":
        return eligible
    terminal = tuple(
        node.node_fingerprint
        for node in graph.nodes
        if "stored_terminal" in node.root_roles and node.diagnostic_eligible
    )
    intermediate = tuple(node for node in eligible if node not in terminal)
    return (*terminal, *intermediate[:maximum_intermediate_nodes])


@dataclass(frozen=True, slots=True)
class ConstructionEntry:
    definition: FactorDefinition
    graph: FactorConstructionGraph
    expressions_by_node: Mapping[str, ExpressionNode]

    def resolve_nodes(
        self,
        node_fingerprints: tuple[str, ...],
        *,
        require_eligible: bool = True,
    ) -> dict[str, ExpressionNode]:
        if len(set(node_fingerprints)) != len(node_fingerprints):
            raise ValueError("probe node fingerprints must be unique")
        nodes = {item.node_fingerprint: item for item in self.graph.nodes}
        resolved: dict[str, ExpressionNode] = {}
        for fingerprint in node_fingerprints:
            metadata = nodes.get(fingerprint)
            expression = self.expressions_by_node.get(fingerprint)
            if metadata is None or expression is None:
                raise ValueError(
                    f"probe node is not part of construction snapshot: {fingerprint}"
                )
            if require_eligible and not metadata.diagnostic_eligible:
                raise ValueError(f"probe node is not diagnostic eligible: {fingerprint}")
            resolved[fingerprint] = expression
        return resolved


@dataclass(frozen=True, slots=True)
class ConstructionIndex:
    entries: Mapping[str, ConstructionEntry]
    checkpoint_policy_fingerprint: str
    index_fingerprint: str

    def graph(self, definition_id: str) -> FactorConstructionGraph:
        try:
            return self.entries[definition_id].graph
        except KeyError as error:
            raise LookupError(f"unknown factor definition: {definition_id}") from error

    def entry(self, definition_id: str) -> ConstructionEntry:
        self.graph(definition_id)
        return self.entries[definition_id]

    def resolve_probe_nodes(
        self,
        definition_id: str,
        node_fingerprints: tuple[str, ...],
        *,
        require_eligible: bool = True,
    ) -> dict[str, ExpressionNode]:
        return self.entry(definition_id).resolve_nodes(
            node_fingerprints,
            require_eligible=require_eligible,
        )


def _walk(node: ExpressionNode) -> tuple[ExpressionNode, ...]:
    return (node, *(child for item in node.args for child in _walk(item)))


def _expression_lookup(
    definition: FactorDefinition,
    graph: FactorConstructionGraph,
) -> Mapping[str, ExpressionNode]:
    roots = [definition.raw_expression]
    research_view = bound_research_view(definition)
    if research_view is not None:
        roots.append(research_view)
    expressions = {
        sha256_hexdigest(node.model_dump(mode="json")): node
        for root in roots
        for node in _walk(root)
    }
    mapping: dict[str, ExpressionNode] = {}
    for node in graph.nodes:
        expression = expressions.get(node.expression_fingerprint)
        if expression is None:
            raise RuntimeError(
                f"construction node has no AST mapping: {definition.definition_id}/"
                f"{node.node_fingerprint}"
            )
        mapping[node.node_fingerprint] = expression
    return MappingProxyType(mapping)


def build_construction_index() -> ConstructionIndex:
    manifest = load_factor_registry()
    entries: dict[str, ConstructionEntry] = {}
    graph_documents: list[dict[str, object]] = []
    for definition in manifest.definitions:
        entry = construction_entry(definition.definition_id)
        graph = entry.graph
        entries[definition.definition_id] = entry
        graph_documents.append(
            {
                "definition_id": definition.definition_id,
                "graph_fingerprint": graph.graph_fingerprint,
            }
        )
    index_fingerprint = sha256_hexdigest(
        {
            "contract": "v0.24.factor_construction_index.v1",
            "checkpoint_policy_fingerprint": DIAGNOSTIC_CHECKPOINT_FINGERPRINT,
            "graphs": tuple(graph_documents),
        }
    )
    return ConstructionIndex(
        entries=MappingProxyType(entries),
        checkpoint_policy_fingerprint=DIAGNOSTIC_CHECKPOINT_FINGERPRINT,
        index_fingerprint=index_fingerprint,
    )


@lru_cache(maxsize=512)
def construction_entry(definition_id: str) -> ConstructionEntry:
    manifest = load_factor_registry()
    definition = next(
        (item for item in manifest.definitions if item.definition_id == definition_id),
        None,
    )
    if definition is None:
        raise LookupError(f"unknown factor definition: {definition_id}")
    graph = _build_factor_construction_graph(definition_id)
    return ConstructionEntry(
        definition=definition,
        graph=graph,
        expressions_by_node=_expression_lookup(definition, graph),
    )


@lru_cache(maxsize=1)
def construction_index() -> ConstructionIndex:
    return build_construction_index()
