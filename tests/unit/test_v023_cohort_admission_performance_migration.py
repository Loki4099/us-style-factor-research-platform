from __future__ import annotations

import ast
from pathlib import Path


def _source() -> str:
    return (
        Path(__file__).parents[2]
        / "migrations"
        / "versions"
        / "20260824_149_v023_cohort_admission_performance.py"
    ).read_text(encoding="utf-8")


def test_cohort_admission_uses_equi_join_after_interval_expansion() -> None:
    sql = _source()
    ast.parse(sql)

    assert 'down_revision = "20260824_148_v023_fold_ckpt"' in sql
    assert "interval_session AS" in sql
    assert "rolling_readiness.session_date=interval_session.session_date" in sql
    assert "rolling_readiness.session_date BETWEEN" not in sql
    assert "ROWS BETWEEN 503 PRECEDING AND CURRENT ROW" in sql
    assert "bar.dataset_publication_id=NEW.dataset_publication_id" in sql


def test_cohort_admission_performance_downgrade_is_fail_closed() -> None:
    assert "Cannot restore spill-prone" in _source()


def test_cohort_writer_uses_bounded_transaction_local_work_mem() -> None:
    source = (
        Path(__file__).parents[2]
        / "src"
        / "style_rotation"
        / "experiment"
        / "evaluation_cohort.py"
    ).read_text(encoding="utf-8")
    assert "SET LOCAL work_mem='64MB'" in source
    assert "ANALYZE experiment.v022_evaluation_cohort_session" in source
    assert "ANALYZE experiment.v022_cohort_eligibility_interval" in source
