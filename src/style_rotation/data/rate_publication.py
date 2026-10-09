"""Stable rate provenance and explicit object publication, never reader fallback."""

from pathlib import Path

from sqlalchemy import text


def validate_rate_provenance(revision, load):
    """Validate every parent of a derived rate; return its own stable admission.

    Production assessments are consumers, never origins. Different dated source
    revisions are valid parents; an arbitrary ancestor cannot qualify a child.
    """
    active, done = set(), {}

    def visit(key):
        if key in active:
            raise ValueError("rate_source_provenance_cycle")
        if key in done:
            return done[key]
        active.add(key)
        node = load(key)
        if node is None or node["dataset_key"] != "reference_rate_observation":
            raise ValueError("rate_source_revision_missing_or_wrong_domain")
        assessments = node["assessments"]
        origins = [q for q in assessments if q["policy_key"] == "dgs3mo_research_available_rate_v1"]
        derived_policies = {
            "continuous_research_v030": "accepted_production_facts",
            "historical_reviewed_v030": "accepted_production",
        }
        derived = [q for q in assessments if q["policy_key"] in derived_policies]
        if len(origins) == 1 and not derived:
            result = origins[0]["quality_assessment_id"]
        elif not origins and len(derived) == 1:
            parents = node["parents"]
            if len(parents) != 2 or {p["role"] for p in parents} != {
                "prior_research",
                derived_policies[derived[0]["policy_key"]],
            }:
                raise ValueError("rate_source_derived_inputs_incomplete")
            for parent in parents:
                value = load(parent["input_id"])
                if value is None or value["revision_fingerprint"] != parent["input_fingerprint"]:
                    raise ValueError("rate_source_parent_fingerprint_differs")
                visit(parent["input_id"])
            result = derived[0]["quality_assessment_id"]
        else:
            raise ValueError("rate_source_quality_requires_unique_admitted_origin")
        active.remove(key)
        done[key] = result
        return result

    return visit(revision)


def canonical_rate_quality(engine, revision):
    """Read-only source validation across original and automatic derived revisions."""
    with engine.connect() as c:
        cache = {}

        def load(key):
            if key not in cache:
                row = (
                    c.execute(
                        text(
                            "SELECT dataset_key,revision_fingerprint FROM "
                            "data.dataset_revision WHERE "
                            "dataset_revision_id=:id"
                        ),
                        {"id": key},
                    )
                    .mappings()
                    .one_or_none()
                )
                if row is None:
                    cache[key] = None
                else:
                    cache[key] = dict(
                        row,
                        assessments=list(
                            c.execute(
                                text(
                                    "SELECT quality_assessment_id,policy_key FROM "
                                    "data.dataset_quality_assessment "
                                    "WHERE dataset_revision_id=:id AND "
                                    "usage_profile='research_backtest' AND "
                                    "admission_status='passed' AND blocker_count=0"
                                ),
                                {"id": key},
                            ).mappings()
                        ),
                        parents=list(
                            c.execute(
                                text(
                                    "SELECT input_id,input_fingerprint,role FROM "
                                    "data.dataset_revision_input "
                                    "WHERE dataset_revision_id=:id "
                                    "AND input_kind='dataset_revision' "
                                    "ORDER BY "
                                    "ordinal"
                                ),
                                {"id": key},
                            ).mappings()
                        ),
                    )
            return cache[key]

        return validate_rate_provenance(revision, load)


def publish_rate_location(engine, data_root, publication_root, revision, fingerprint):
    """Verify every object before explicit locator registration; safe to repeat."""
    from style_rotation.data.ingestion.research import register_location
    from style_rotation.data.revision.contracts import load_dataset_revision_manifest
    from style_rotation.data.revision.reader import DatasetReadRequest, read_dataset_revision

    data_root, publication_root = Path(data_root).resolve(), Path(publication_root).resolve()
    if not publication_root.is_relative_to(data_root):
        raise ValueError("rate_publication_outside_data_root")
    path = publication_root / "manifests" / (fingerprint + ".json")
    manifest = load_dataset_revision_manifest(path)
    if (
        manifest.dataset_key != "reference_rate_observation"
        or manifest.revision_fingerprint != fingerprint
    ):
        raise ValueError("rate_publication_manifest_identity_differs")
    result = read_dataset_revision(
        object_root=publication_root / "objects", manifest=manifest, request=DatasetReadRequest()
    )
    if len(result.frame) != manifest.row_count:
        raise ValueError("rate_publication_row_count_differs")
    register_location(engine, data_root, revision, fingerprint, path)
    return {
        "revision": str(revision),
        "fingerprint": fingerprint,
        "rows": len(result.frame),
        "manifest": path.relative_to(data_root).as_posix(),
    }
