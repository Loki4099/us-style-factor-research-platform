"""Read-only project/API inventory; writes evidence only under v0.26/inventory."""
from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.documentation import research_taxonomy
from style_rotation.factor.series import factor_dependency_roles
from style_rotation.factor.library_contracts import walk_expression


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "v0.26" / "inventory"


def get(path: str):
    try:
        with urlopen("http://127.0.0.1:8000" + path, timeout=20) as response:
            return json.load(response)
    except Exception as error:
        return {"inventory_error": str(error)}


def main():
    OUT.mkdir(exist_ok=True)
    registry = load_factor_registry()
    rows = []
    for item in registry.definitions:
        roles = factor_dependency_roles(registry, item)
        axis_ok = item.entity_axis == "security_panel"
        roles_ok = set(roles) <= {"calendar", "valuation_market"}
        taxonomy = research_taxonomy(item)
        rows.append({
            "definition_id": item.definition_id,
            "namespace": item.namespace,
            "family": item.family_key,
            "display_name": item.display_name,
            "axis": item.entity_axis,
            "current_dimension": taxonomy.primary_dimension_zh,
            "formula": item.source_formula,
            "fields": "|".join(sorted({str(n.params['field_key']) for n in walk_expression(item.raw_expression) if n.op == "Field"})),
            "roles": "|".join(roles),
            "required_history_sessions": item.history.required_history_sessions,
            "input_history_sessions": item.history.input_history_sessions,
            "stored_terminal": item.stored_terminal,
            "framework_static_gate": "passes_static_gate_not_runtime_verified" if axis_ok and roles_ok else ("blocked_output_axis" if not axis_ok else "blocked_external_dependency"),
            "proposed_collection": "deferred_macro" if item.family_key == "yield_curve" else ("Qlib Alpha158" if item.namespace.startswith("qlib") else "Classic Technical Factors"),
            "expression_fingerprint": item.expression_fingerprint,
        })
    with (OUT / "factor-definitions.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    health = get('/api/v2/health')
    facets = get('/api/v2/current/factor-library/facets')
    pools = get('/api/v2/current/asset-pools')
    products = get('/api/v2/current/products')
    product_items = products.get('items', [])
    product_snapshots = []
    for product in product_items:
        if product['lifecycle_state'] != 'active':
            continue
        detail = get('/api/v2/current/products/' + product['product_key'])
        retained = {key: detail[key] for key in ('inventory_error', 'contract_version', 'summary', 'selected_version_id', 'versions', 'method') if key in detail}
        product_snapshots.append({'product_key': product['product_key'], 'detail': retained})
    readiness = {p['activation_channel']: get('/api/v2/current/framework/source-readiness/' + p['activation_channel']) for p in pools.get('items', [])}
    data_root = Path(json.loads((ROOT / 'deployment/active-runtime.json').read_text(encoding='utf-8'))['output_root'])
    snapshot = {
        'observed_at_utc': datetime.now(timezone.utc).isoformat(),
        'method': 'Local registry, read-only HTTP GET, filesystem directory existence. No experiment submission, data refresh, product mutation or database write.',
        'health': health,
        'factor_count': len(rows),
        'namespace_counts': dict(Counter(r['namespace'] for r in rows)),
        'static_gate_counts': dict(Counter(r['framework_static_gate'] for r in rows)),
        'facets': facets,
        'asset_pools': pools,
        'source_readiness': readiness,
        'product_state_counts': dict(Counter(p['lifecycle_state'] for p in product_items)),
        'active_product_keys': [p['product_key'] for p in product_items if p['lifecycle_state'] == 'active'],
        'active_product_detail_errors': [p['product_key'] for p in product_snapshots if 'inventory_error' in p['detail']],
        'data_root_exists': data_root.is_dir(),
        'limitations': ['Static gates do not prove numerical correctness or historical coverage.', 'No new backtest or database restore performed.', 'Docker CLI status unavailable under current permissions; HTTP health and readiness are checked separately.'],
    }
    (OUT / 'system-snapshot.json').write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
    (OUT / 'active-product-details.json').write_text(json.dumps(product_snapshots, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:snapshot[k] for k in ('factor_count','namespace_counts','static_gate_counts','product_state_counts','source_readiness','active_product_detail_errors','data_root_exists')}, ensure_ascii=True, indent=2))
    print('active product detail keys:', list(product_snapshots[0]['detail']) if product_snapshots else [])


if __name__ == '__main__':
    main()
