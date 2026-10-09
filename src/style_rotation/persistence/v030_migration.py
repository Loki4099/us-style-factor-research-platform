"""Candidate-only Alembic path; default v0.26 migration head stays frozen."""

from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from sqlalchemy.engine import make_url

from style_rotation.persistence.database import alembic_config

ROOT = Path(__file__).resolve().parents[3]
CANDIDATE_DATABASE = "style_rotation_v030_candidate"


def upgrade_candidate(database_url: str) -> None:
    url = make_url(database_url)
    if url.host not in {"localhost", "127.0.0.1"} or url.database != CANDIDATE_DATABASE:
        raise ValueError("v0.30 migration requires the exact local candidate database")
    config = alembic_config(database_url)
    config.set_main_option(
        "version_locations",
        os.pathsep.join(str(ROOT / "migrations" / p) for p in ("v024_versions", "v030_versions")),
    )
    command.upgrade(config, "20261008_041_lifecycle_head")
