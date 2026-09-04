from __future__ import annotations

from pathlib import Path

import pytest

from style_rotation.cli.main import build_parser, main
from style_rotation.config.current_release import (
    require_current_database_runtime,
    require_current_worker,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "argv",
    [
        ["modules", "--json"],
        ["bootstrap", "catalogs"],
        ["bootstrap", "asset-registry"],
        ["bootstrap", "asset-identities"],
        ["bootstrap", "data-contracts"],
        ["factor", "bootstrap"],
        ["signal", "bootstrap"],
        ["model", "bootstrap"],
        ["strategy", "bootstrap"],
        ["experiment", "run-release-suite"],
    ],
)
def test_v024_quarantines_commands_that_publish_legacy_identities(
    argv: list[str],
) -> None:
    with pytest.raises(ValueError, match="v0.24_legacy_cli_quarantined"):
        main(argv)


@pytest.mark.parametrize(
    ("relative_path", "worker_key"),
    [
        ("src/style_rotation/cli/suite_worker.py", "suite_worker"),
        ("src/style_rotation/cli/asset_data_export_worker.py", "asset_data_export_worker"),
        ("src/style_rotation/cli/product_worker.py", "product_worker"),
        (
            "src/style_rotation/cli/processing_diagnostic_worker.py",
            "processing_diagnostic_worker",
        ),
    ],
)
def test_retired_worker_entrypoints_are_deleted_and_cannot_be_admitted(
    relative_path: str,
    worker_key: str,
) -> None:
    assert not (PROJECT_ROOT / relative_path).exists()
    with pytest.raises(RuntimeError, match="v0.24_worker_not_declared"):
        require_current_worker(worker_key)


def test_database_mutations_use_the_active_fresh_baseline() -> None:
    assert require_current_database_runtime("test database mutation") is None

    database_source = (
        PROJECT_ROOT / "src/style_rotation/persistence/database.py"
    ).read_text(encoding="utf-8")
    assert database_source.count("require_current_database_runtime(") == 3
    migration_source = (PROJECT_ROOT / "migrations/env.py").read_text(encoding="utf-8")
    assert "V024_METADATA" in migration_source
    assert "style_rotation.catalog.models" not in migration_source


def test_top_level_cli_only_advertises_verified_v024_commands() -> None:
    help_text = build_parser().format_help()

    assert "{db,api}" in help_text
    for retired_command in (
        "modules",
        "bootstrap",
        "factor",
        "signal",
        "model",
        "strategy",
        "experiment",
        "backup",
    ):
        assert retired_command not in help_text
