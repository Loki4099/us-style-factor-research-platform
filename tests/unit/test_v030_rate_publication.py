from unittest.mock import MagicMock
from uuid import uuid4

import pandas as pd
import pytest

from style_rotation.data.rate_publication import publish_rate_location
from style_rotation.data.revision.contracts import publish_dataset_revision


def test_derived_rate_admission_survives_two_generations_and_rejects_bad_parents():
    from copy import deepcopy

    from style_rotation.data.rate_publication import validate_rate_provenance

    def root(key):
        return dict(
            dataset_key="reference_rate_observation",
            revision_fingerprint=key,
            assessments=[
                dict(
                    policy_key="dgs3mo_research_available_rate_v1",
                    quality_assessment_id="quality-" + key,
                )
            ],
            parents=[],
        )

    def derived(key, first, second):
        return dict(
            dataset_key="reference_rate_observation",
            revision_fingerprint=key,
            assessments=[
                dict(policy_key="continuous_research_v030", quality_assessment_id="quality-" + key)
            ],
            parents=[
                dict(input_id=first, input_fingerprint=first, role="prior_research"),
                dict(input_id=second, input_fingerprint=second, role="accepted_production_facts"),
            ],
        )

    graph = {k: root(k) for k in ("original", "tail1", "tail2")}
    graph.update(
        child=derived("child", "original", "tail1"),
        grandchild=derived("grandchild", "child", "tail2"),
    )
    assert validate_rate_provenance("grandchild", graph.get) == "quality-grandchild"
    # The initial reviewed historical publication is also a derived node,
    # with its original explicit parent role; it is never an origin shortcut.
    historical = deepcopy(graph)
    historical["child"]["assessments"][0]["policy_key"] = "historical_reviewed_v030"
    historical["child"]["parents"][1]["role"] = "accepted_production"
    assert validate_rate_provenance("grandchild", historical.get) == "quality-grandchild"
    historical["tail1"]["assessments"] = []
    with pytest.raises(ValueError, match="unique_admitted_origin"):
        validate_rate_provenance("grandchild", historical.get)
    assert validate_rate_provenance("grandchild", graph.get) == "quality-grandchild"
    for mutation, message in [
        (lambda g: g["tail2"].update(assessments=[]), "unique_admitted_origin"),
        (
            lambda g: g["child"]["parents"][0].update(input_fingerprint="wrong"),
            "fingerprint_differs",
        ),
        (
            lambda g: g["child"]["parents"][0].update(
                input_id="grandchild", input_fingerprint="grandchild"
            ),
            "cycle",
        ),
        (lambda g: g["tail2"].update(dataset_key="market_daily_bar"), "wrong_domain"),
        (lambda g: g["child"].update(parents=g["child"]["parents"][:1]), "inputs_incomplete"),
        (
            lambda g: g["tail2"]["assessments"].append(
                dict(policy_key="dgs3mo_research_available_rate_v1", quality_assessment_id="other")
            ),
            "unique_admitted_origin",
        ),
    ]:
        broken = deepcopy(graph)
        mutation(broken)
        with pytest.raises(ValueError, match=message):
            validate_rate_provenance("grandchild", broken.get)


def test_rate_publication_verifies_files_before_registering(monkeypatch, tmp_path):
    root = tmp_path / "asset-data"
    folder = root / "production-current/shared/reference-rate"
    frame = pd.DataFrame(
        {
            "series_key": ["dgs3mo_daily"],
            "observation_date": [pd.Timestamp("2026-10-05")],
            "available_date": [pd.Timestamp("2026-10-06")],
            "rate_percent": [3.5],
        }
    )
    manifest = publish_dataset_revision(
        object_root=folder / "objects",
        manifest_root=folder / "manifests",
        dataset_key="reference_rate_observation",
        domain="reference_rate_observation",
        subject_identity="series_key",
        time_axis="observation_date",
        availability_axis="available_date",
        frame=frame.set_index(["series_key", "observation_date"]),
        generation_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        cleaning_version_fingerprint="c" * 64,
        source_identity_by_subject={"dgs3mo_daily": ("d" * 64,)},
    )
    registration = MagicMock()
    monkeypatch.setattr("style_rotation.data.ingestion.research.register_location", registration)
    revision = uuid4()
    result = publish_rate_location(None, root, folder, revision, manifest.revision_fingerprint)
    assert result["rows"] == 1
    registration.assert_called_once()
    registration.reset_mock()
    with pytest.raises(ValueError, match="outside_data_root"):
        publish_rate_location(
            None, tmp_path / "other", folder, revision, manifest.revision_fingerprint
        )
    part = manifest.partitions[0]
    (folder / "objects" / part.relative_object_path).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="object size differs"):
        publish_rate_location(None, root, folder, revision, manifest.revision_fingerprint)
    registration.assert_not_called()
