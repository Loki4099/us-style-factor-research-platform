# MigratoryBird v0.24 Factor information

Factor information is a read-only research view over the frozen v0.24 Factor
registry. It does not introduce another Factor definition store or duplicate
runtime semantics in PostgreSQL.

## Authority boundary

- `v0.24/registries/factors.v0.24.0.json` remains the authority for Factor
  identity, typed expressions, history, direction, availability, and evidence.
- `style_rotation.factor.documentation` deterministically derives bilingual
  taxonomy, interpretation notes, copyable formulas, symbols, parameters, and
  calculation steps from that frozen definition.
- PostgreSQL stores materialized Factor Series identities and revisions. It is
  not a second editable catalog of Factor descriptions.
- The information UI is read-only and cannot select, remove, transform, or
  otherwise change a Factor used by an Experiment.

## Current API

- `GET /api/v2/current/factor-library/{definition_id}` returns the complete
  definition and research-documentation view.
- `GET /api/v2/current/factor-library/{definition_id}/construction` returns the
  closed calculation graph used by the shared Factor runtime.

## Acceptance

Every frozen Factor definition must provide non-empty Chinese and English
research summaries, a rendered raw formula, at least one calculation step,
evidence provenance, stable documentation fingerprints, and a construction
graph whose root resolves to a published node. Frontend tests additionally
prove that opening and closing information does not change Factor selection.
