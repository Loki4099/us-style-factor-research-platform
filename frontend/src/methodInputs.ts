export interface MethodInputSummary {
  definitionId: string;
  displayName: string;
  kind: "base" | "interaction";
}

export function experimentMethodInputs(
  configuration: Record<string, unknown>,
  display: Record<string, unknown>,
): MethodInputSummary[] {
  const selection = record(configuration.factor_selection);
  const schema = record(selection?.model_feature_schema);
  const ordered = stringArray(schema?.ordered_definition_ids);
  const fallback = stringArray(selection?.ordered_definition_ids);
  const displaySelection = record(display.factor_selection);
  const definitions = Array.isArray(displaySelection?.definitions)
    ? displaySelection.definitions as unknown[]
    : [];
  const names = new Map(definitions.flatMap((item) => {
    const row = record(item);
    const id = typeof row?.definition_id === "string" ? row.definition_id : null;
    if (!id) return [];
    const name = typeof row?.display_name === "string" ? row.display_name : id;
    return [[id, name] as const];
  }));
  const interactions = new Map(
    (Array.isArray(schema?.interactions) ? schema.interactions : []).flatMap((item) => {
      const row = record(item);
      const output = typeof row?.output_key === "string" ? row.output_key : null;
      return output && row ? [[output, row] as const] : [];
    }),
  );
  return (ordered.length ? ordered : fallback).map((definitionId) => {
    const interaction = interactions.get(definitionId);
    if (!interaction) {
      return { definitionId, displayName: names.get(definitionId) ?? definitionId, kind: "base" };
    }
    const asset = typeof interaction.asset_definition_id === "string"
      ? interaction.asset_definition_id
      : "";
    const context = typeof interaction.context_definition_id === "string"
      ? interaction.context_definition_id
      : "";
    return {
      definitionId,
      displayName: `${names.get(asset) ?? asset} × ${names.get(context) ?? context}`,
      kind: "interaction",
    };
  });
}

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function stringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}
