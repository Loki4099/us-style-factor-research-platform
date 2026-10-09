"""Offline explicit contract/input activation; no investment formula or signed evidence rewrite."""

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import create_engine, text

from style_rotation.config.contract_release import load_contract_release
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import V024BaselineRepository
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.persistence.v030_migration import upgrade_candidate
from style_rotation.product.execution_binding import publish_execution_binding

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.30/p1/unified-migration"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    cfg = json.loads((ROOT / "deployment/v030-runtime.json").read_bytes())
    path = ROOT / "v0.30/contracts/contract_release.v0.30.0.json"
    release = load_contract_release(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    upgrade_candidate(cfg["database_url"])
    with engine.connect() as lease:
        acquired = []
        try:
            for key in (250018525, 300029001):
                if not lease.scalar(text("SELECT pg_try_advisory_lock(:key)"), dict(key=key)):
                    raise ValueError("contract_switch_requires_stopped_client_and_worker")
                acquired.append(key)
            with engine.connect() as c:
                if (
                    c.scalar(text("SELECT count(*) FROM catalog.listing_identity_resolution"))
                    != 398
                ):
                    raise ValueError("canonical_identity_migration_incomplete")
                products = list(
                    c.execute(
                        text("""SELECT v.product_version_id,v.stable_product_key,
                    v.resolved_configuration,d.lifecycle_state FROM product.product_version v
                    JOIN product.deployment d
                    ON d.deployed_product_version_id=v.product_version_id""")
                    ).mappings()
                )
            # Review exact canonical reference bindings before activating a process contract.
            from style_rotation.data.asset_pool import AssetPoolService
            from style_rotation.data.canonical_references import canonical_reference_bindings
            from style_rotation.data.production import PRODUCTION_LANES

            pools = AssetPoolService(engine)
            for lane in PRODUCTION_LANES.values():
                pool = pools.resolve(
                    profile="research_backtest", activation_channel=lane.research_source_channel
                )
                refs = canonical_reference_bindings(
                    engine, Path(cfg["output_root"]) / "asset-data", pool
                )
                if any(
                    pool.binding(role).dataset_revision_id != value.dataset_revision_id
                    for role, value in refs.items()
                ):
                    raise ValueError("canonical_reference_publication_pending:" + lane.lane)
            component = next(c for c in release.components if c.kind == "data_contracts")
            catalog = DataContractsCatalog.model_validate_json(
                (path.parent / component.path).read_bytes()
            )
            V024BaselineRepository(engine).register_dataset_definitions(
                catalog, contract_release_sha256=digest, data_contract_sha256=component.sha256
            )
            bindings = []
            for product in products:
                if "framework_selection" not in product["resolved_configuration"]:
                    continue
                fingerprint = publish_execution_binding(
                    engine, product["product_version_id"], product["resolved_configuration"], digest
                )
                bindings.append(
                    dict(
                        product=product["stable_product_key"],
                        version=str(product["product_version_id"]),
                        fingerprint=fingerprint,
                        lifecycle=str(product["lifecycle_state"]),
                    )
                )
            receipt = dict(
                release_sha256=digest,
                bindings=bindings,
                applied=False,
                historical_product_evidence_unchanged=True,
            )
            if args.apply:
                identity = dict(
                    release_key=release.release_key,
                    system_version=release.contract_version,
                    alembic_revision="20261006_038_execution_binding",
                    contract_release_sha256=digest,
                )
                baseline = sha256_hexdigest(identity)
                with engine.begin() as c:
                    c.execute(
                        text("""INSERT INTO ops.database_baseline
                        (database_baseline_id,release_key,system_version,alembic_revision,
                         contract_release_sha256,activated_at,baseline_fingerprint)
                        VALUES(:id,:release_key,:system_version,:alembic_revision,
                         :contract_release_sha256,now(),:fingerprint) ON CONFLICT DO NOTHING"""),
                        dict(identity, id=uuid5(NAMESPACE_URL, baseline), fingerprint=baseline),
                    )
                    found = c.scalar(
                        text(
                            "SELECT baseline_fingerprint FROM ops.database_baseline "
                            "WHERE release_key=:key"
                        ),
                        dict(key=release.release_key),
                    )
                    if found != baseline:
                        raise ValueError("current_baseline_differs")
                pointer = ROOT / "src/style_rotation/config/current_release.json"
                active = ROOT / "deployment/active-runtime.json"
                candidate = ROOT / "deployment/v030-runtime.json"
                documents = {p: json.loads(p.read_bytes()) for p in (pointer, active, candidate)}
                documents[pointer].update(
                    release_key=release.release_key,
                    system_version="0.30.0",
                    display_version="v0.30",
                    workspace_epoch="MigratoryBird-v0.30",
                    database_transition="v030_verified_database_active",
                    active_instance_started_at=datetime.now(UTC).isoformat(),
                    contract_release=dict(
                        manifest_path=path.relative_to(ROOT).as_posix(), manifest_sha256=digest
                    ),
                )
                for p in (active, candidate):
                    documents[p]["release_sha256"] = digest
                originals = {p: p.read_bytes() for p in documents}
                changed = []
                try:
                    for p, doc in documents.items():
                        temporary = p.with_suffix(p.suffix + ".migration-tmp")
                        temporary.write_text(
                            json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                        )
                        os.replace(temporary, p)
                        changed.append(p)
                except BaseException:
                    for p in changed:
                        p.write_bytes(originals[p])
                    raise
                receipt["applied"] = True
            (OUT / "execution-contract-activation.json").write_text(
                json.dumps(receipt, indent=2), encoding="utf-8"
            )
            print(
                json.dumps(
                    dict(applied=receipt["applied"], products=len(bindings), release_sha256=digest)
                )
            )
        finally:
            for key in reversed(acquired):
                lease.execute(text("SELECT pg_advisory_unlock(:key)"), dict(key=key))


if __name__ == "__main__":
    main()
