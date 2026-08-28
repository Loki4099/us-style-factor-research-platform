from pathlib import Path


def test_current_suite_worker_identity_migration_removes_legacy_length_cap() -> None:
    source = Path(
        "migrations/versions/20260827_169_current_suite_worker_identity.py"
    ).read_text(encoding="utf-8")

    assert "ALTER COLUMN worker_key TYPE text" in source
    assert 'down_revision = "20260827_168_current_intent"' in source
