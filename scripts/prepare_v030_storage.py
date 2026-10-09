"""Provision exactly one lake volume; reuse the P0 restored DB without copying it."""

import json
import subprocess
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from style_rotation.persistence.v030_migration import upgrade_candidate

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports/v0.30/p1"


def docker(*args):
    p = subprocess.run(["docker", *args], capture_output=True, text=True, check=True)
    return p.stdout


def main():
    cfg = json.loads((ROOT / "deployment/active-runtime.json").read_bytes())
    recovery = json.loads(
        (ROOT / "reports/v0.30/p0-20260929/backup-restore-check.json").read_bytes()
    )
    url = make_url(cfg["database_url"])
    if url.host not in {"localhost", "127.0.0.1"} or url.database != "style_rotation_v026_s6":
        raise ValueError("storage preparation requires the verified local v0.26 baseline")
    target = "style_rotation_v030_candidate"
    old = recovery["restore_database"]
    assert old.startswith("style_rotation_p0_restore_") and old.replace("_", "").isalnum()
    before = json.loads(docker("inspect", "migratorybird-v025-p1-postgres"))[0]
    assert before["Mounts"][0]["Name"] == "migratorybird_v025_p1_postgres"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        exists = c.scalar(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": target})
        if not exists:
            assert c.scalar(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": old})
            assert (
                c.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname=:n"), {"n": old})
                == 0
            )
            c.exec_driver_sql(f'ALTER DATABASE "{old}" RENAME TO "{target}"')
    candidate = url.set(database=target).render_as_string(hide_password=False)
    upgrade_candidate(candidate)
    volumes = docker("volume", "ls", "--format", "{{.Name}}").splitlines()
    if "migratorybird_data_lake" not in volumes:
        docker(
            "volume",
            "create",
            "--label",
            "org.migratorybird.role=raw-lake",
            "migratorybird_data_lake",
        )
    containers = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    if "migratorybird-data-lake" not in containers:
        # Reuse Python already installed; reject images with implicit anonymous volumes.
        lake_image = json.loads(docker("image", "inspect", "python:3.12-slim"))[0]
        assert not lake_image["Config"].get("Volumes")
        docker(
            "run",
            "-d",
            "--name",
            "migratorybird-data-lake",
            "--label",
            "org.migratorybird.role=raw-lake",
            "--read-only",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "32",
            "--memory",
            "64m",
            "--restart",
            "unless-stopped",
            "--mount",
            "type=volume,source=migratorybird_data_lake,target=/lake",
            "--entrypoint",
            "sh",
            lake_image["Id"],
            "-c",
            "exec sleep infinity",
        )
    else:
        existing = json.loads(docker("inspect", "migratorybird-data-lake"))[0]
        mounts = [m for m in existing["Mounts"] if m["Destination"] == "/lake"]
        if (
            existing["Config"].get("Labels", {}).get("org.migratorybird.role") != "raw-lake"
            or len(mounts) != 1
            or mounts[0].get("Name") != "migratorybird_data_lake"
            or mounts[0]["Destination"] != "/lake"
        ):
            raise ValueError("existing container is not the owned single-volume lake")
        docker("start", "migratorybird-data-lake")
    from style_rotation.data.ingestion.lake import DockerVolumeBlobStore

    DockerVolumeBlobStore()
    report = {
        "candidate_database": target,
        "reused_restore_database": old,
        "new_database_copies": 0,
        "postgres_container": before["Name"].lstrip("/"),
        "postgres_volume": "migratorybird_v025_p1_postgres",
        "lake_container": "migratorybird-data-lake",
        "lake_volume": "migratorybird_data_lake",
        "new_containers": 1,
        "new_volumes": 1,
        "image_builds": 0,
        "container_role": "filesystem gateway, to be replaced in place by data-worker at P1-3",
        "active_database_unchanged": url.database,
        "default_migration_head_unchanged": True,
    }
    REPORT.mkdir(parents=True, exist_ok=True)
    (REPORT / "storage-layout.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report))


if __name__ == "__main__":
    main()
