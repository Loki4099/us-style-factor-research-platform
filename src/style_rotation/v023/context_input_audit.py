from __future__ import annotations

from dataclasses import dataclass

from style_rotation.factor.library_contracts import ExpressionNode
from style_rotation.v023.factor_library_catalog import build_factor_library_manifest


@dataclass(frozen=True, slots=True)
class ContextDefinitionInputStatus:
    definition_id: str
    required_input_keys: tuple[str, ...]
    missing_input_keys: tuple[str, ...]

    @property
    def runnable(self) -> bool:
        return not self.missing_input_keys


@dataclass(frozen=True, slots=True)
class ContextInputCoverage:
    available_input_keys: tuple[str, ...]
    definitions: tuple[ContextDefinitionInputStatus, ...]

    @property
    def runnable_definition_count(self) -> int:
        return sum(item.runnable for item in self.definitions)

    @property
    def blocked_definition_count(self) -> int:
        return len(self.definitions) - self.runnable_definition_count

    @property
    def complete(self) -> bool:
        return self.blocked_definition_count == 0


def audit_context_inputs(available_input_keys: set[str]) -> ContextInputCoverage:
    contexts = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "context"
    )
    statuses = tuple(
        ContextDefinitionInputStatus(
            definition_id=item.definition_id,
            required_input_keys=required,
            missing_input_keys=tuple(
                key for key in required if key not in available_input_keys
            ),
        )
        for item in contexts
        for required in (tuple(sorted(_field_keys(item.raw_expression))),)
    )
    return ContextInputCoverage(tuple(sorted(available_input_keys)), statuses)


def _field_keys(node: ExpressionNode) -> set[str]:
    values = (
        {str(node.params["field_key"])}
        if node.op == "Field"
        else set()
    )
    for child in node.args:
        values.update(_field_keys(child))
    return values
