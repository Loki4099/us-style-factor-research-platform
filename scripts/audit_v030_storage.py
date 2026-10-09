"""Read-only container and disk inventory, with no global cleanup operations."""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.repository import IngestionRepository

ROOT = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def main():
    cfg = json.loads((ROOT / "deployment/active-runtime.json").read_bytes())
    url = make_url(cfg["database_url"])
    containers = []
    for name in docker("ps", "-a", "--format", "{{.Names}}").splitlines():
        if name.startswith(("migratorybird", "signalanalysisamerican")):
            obj = json.loads(docker("inspect", name))[0]
            containers.append(
                {
                    "name": name,
                    "image_id": obj["Image"],
                    "state": obj["State"]["Status"],
                    "mounts": [
                        {k: m[k] for k in ("Type", "Name", "Destination") if k in m}
                        for m in obj["Mounts"]
                    ],
                    "readonly_root": obj["HostConfig"]["ReadonlyRootfs"],
                }
            )
    with create_engine(url.set(database="postgres")).connect() as c:
        databases = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT datname,pg_database_size(oid) AS bytes FROM pg_database "
                    "WHERE datname LIKE 'style_rotation%' ORDER BY datname"
                )
            ).mappings()
        ]
    lake = DockerVolumeBlobStore()
    repo = IngestionRepository(
        create_engine(url.set(database="style_rotation_v030_candidate")), lake
    )
    disk = Path.home() / "AppData/Local/Docker/wsl/disk/docker_data.vhdx"
    result = {
        "checked_at": datetime.now(UTC).isoformat(),
        "docker_disk": str(disk),
        "docker_disk_bytes": disk.stat().st_size,
        "project_containers": containers,
        "databases": databases,
        "docker_summary": docker("system", "df"),
        "lake_reconciliation": repo.reconcile(),
        "lake_disk_usage": docker("exec", lake.container, "du", "-sk", "/lake"),
        "cleanup_policy": (
            "Only owned retired resources after new-chain verification; "
            "no system prune; no company project mutation."
        ),
    }
    (ROOT / "reports/v0.30/p1/storage-audit.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
