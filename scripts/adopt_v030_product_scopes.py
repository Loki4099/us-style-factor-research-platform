"""Adopt existing active product selections without changing frozen configurations."""

import json
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.data.investment_scope import ProductInvestmentScopes
from style_rotation.persistence.v030_migration import upgrade_candidate


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    upgrade_candidate(cfg["database_url"])
    engine = create_engine(cfg["database_url"])
    scopes = ProductInvestmentScopes(engine)
    with engine.connect() as c:
        rows = list(
            c.execute(
                text(
                    "SELECT v.product_version_id,v.stable_product_key,v.semantic_fi"
                    "ngerprint FROM product.product_version v JOIN product.deployme"
                    "nt d ON d.deployed_product_version_id=v.product_version_id WHE"
                    "RE d.lifecycle_state='active' ORDER BY v.stable_product_key"
                )
            ).mappings()
        )
    result = []
    for row in rows:
        scope = scopes.adopt_legacy(row["product_version_id"])
        assert scopes.load(row["product_version_id"]) == scope
        result.append(
            dict(
                product=row["stable_product_key"],
                version=str(row["product_version_id"]),
                kind=scope.kind,
                universe=str(scope.universe_id),
                selection_fingerprint=scope.fingerprint,
                original_fingerprint=row["semantic_fingerprint"],
            )
        )
    with engine.connect() as c:
        for row in rows:
            assert (
                c.scalar(
                    text(
                        "SELECT semantic_fingerprint FROM product.product_version WHERE"
                        " product_version_id=:id"
                    ),
                    dict(id=row["product_version_id"]),
                )
                == row["semantic_fingerprint"]
            )
    report = dict(
        products=result, original_versions_unchanged=True, permanent_experiment_tables_added=False
    )
    (root / "reports/v0.30/p1/product-scope-adoption-20260930.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print("Adopted and verified active product scopes:", len(result))
    engine.dispose()


if __name__ == "__main__":
    main()
