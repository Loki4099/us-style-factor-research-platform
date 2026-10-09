"""Start only the two explicitly owned existing stores; never provision replacements."""

import json
import os
import subprocess
import time

STORES = (
    (
        "migratorybird-v025-p1-postgres",
        "migratorybird_v025_p1_postgres",
        "/var/lib/postgresql/data",
    ),
    ("migratorybird-data-lake", "migratorybird_data_lake", "/lake"),
)


def docker(*args):
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        timeout=30,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if result.returncode:
        raise RuntimeError("local_storage_docker_unavailable_or_command_failed:" + args[0])
    return result.stdout


def validate_store(info, name, volume, destination):
    if info.get("Name", "").lstrip("/") != name:
        raise ValueError("local_storage_container_identity_differs")
    mounts = info.get("Mounts", [])
    owned = [m for m in mounts if m.get("Destination") == destination]
    if len(owned) != 1 or owned[0].get("Type") != "volume" or owned[0].get("Name") != volume:
        raise ValueError("local_storage_volume_identity_differs")
    if not owned[0].get("RW") or info.get("HostConfig", {}).get("Privileged"):
        raise ValueError("local_storage_permissions_differ")
    if any("docker.sock" in str(m.get("Destination", "")) for m in mounts):
        raise ValueError("nested_container_mount_not_allowed")
    if destination.endswith("postgresql/data"):
        ports = info.get("HostConfig", {}).get("PortBindings", {}).get("5432/tcp", [])
        if not any(p.get("HostPort") == "55525" and p.get("HostIp") == "127.0.0.1" for p in ports):
            raise ValueError("local_database_port_binding_differs")


def ensure_storage():
    # Validate every store before starting either one. Missing containers fail clearly.
    inspected = [(store, json.loads(docker("inspect", store[0]))[0]) for store in STORES]
    for store, info in inspected:
        validate_store(info, *store)
    for store, info in inspected:
        if not info.get("State", {}).get("Running"):
            docker("start", store[0])
    deadline = time.monotonic() + 60
    while True:
        try:
            docker("exec", STORES[0][0], "pg_isready", "-q")
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise RuntimeError("local_database_not_ready") from None
            time.sleep(1)
    from style_rotation.data.ingestion.lake import DockerVolumeBlobStore

    DockerVolumeBlobStore()  # Also validate the lake's restricted mount contract.
    return {"status": "ready", "stores": [s[0] for s in STORES], "provisioned": False}


if __name__ == "__main__":
    try:
        print(json.dumps(ensure_storage()))
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(
            json.dumps({"status": "unavailable", "reason": type(error).__name__ + ":" + str(error)})
        )
        raise SystemExit(1) from None
