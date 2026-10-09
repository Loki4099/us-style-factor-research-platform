"""Immutable content-addressed raw bytes, independent of relational parsing.

Docker transport uses one named volume in one ordinary container. There is no
Docker daemon/socket inside it and no database or source checkout in this volume.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Protocol

_HASH = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Blob:
    content_hash: str
    relative_path: str
    byte_count: int


class BlobStore(Protocol):
    def put(self, payload: bytes) -> Blob: ...
    def read(self, content_hash: str) -> bytes: ...
    def inventory(self) -> dict[str, tuple[int, str]]: ...
    def uri(self, content_hash: str) -> str: ...


def blob_path(content_hash: str) -> str:
    if not _HASH.fullmatch(content_hash):
        raise ValueError("expected a lowercase SHA-256 digest")
    return f"raw/sha256/{content_hash[:2]}/{content_hash}"


# Arguments are positional, never shell-interpolated. Temporary objects live on
# the same volume; hard-link publication cannot overwrite an existing object.
_PUT = r"""
set -eu
hash="$1"
path="/lake/raw/sha256/${hash%${hash#??}}/$hash"
for directory in /lake/staging /lake/raw /lake/raw/sha256 "$(dirname "$path")"; do
    [ ! -L "$directory" ] || exit 44
    mkdir -p "$directory"
done
tmp=$(mktemp /lake/staging/object.XXXXXXXX)
trap 'rm -f "$tmp"' EXIT HUP INT TERM
cat > "$tmp"
actual=$(sha256sum "$tmp"); actual=${actual%% *}
[ "$actual" = "$hash" ] || exit 42
sync "$tmp"
if ! ln "$tmp" "$path" 2>/dev/null; then
    [ -f "$path" ] && [ ! -L "$path" ] && cmp -s "$tmp" "$path" || exit 43
fi
sync /lake
"""
_INVENTORY = r"""
set -eu
if [ -d /lake/raw ]; then
 find /lake/raw -type f -exec sh -c '
 for file do
  size=$(wc -c < "$file")
  digest=$(sha256sum "$file"); digest=${digest%% *}
  printf "%s\t%s\t%s\n" "${file#/lake/}" "$size" "$digest"
 done' sh {} +
fi
"""


class DockerVolumeBlobStore:
    """Transport for a volume whose ownership/mounts are checked before use."""

    def __init__(
        self,
        container: str = "migratorybird-data-lake",
        volume: str = "migratorybird_data_lake",
    ) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", container + volume):
            raise ValueError("invalid container or volume name")
        self.container, self.volume = container, volume
        info = json.loads(self._docker(["inspect", container]))[0]
        all_mounts = info.get("Mounts", [])
        mounts = [m for m in all_mounts if m["Destination"] == "/lake"]
        extra = [m for m in all_mounts if m["Destination"] != "/lake"]
        if any(m["Type"] != "bind" or m["Destination"] != "/published" for m in extra):
            raise ValueError("unexpected extra lake mount")
        if len(mounts) != 1 or not (
            mounts[0]["Type"] == "volume"
            and mounts[0]["Name"] == volume
            and mounts[0]["Destination"] == "/lake"
            and mounts[0]["RW"]
        ):
            raise ValueError("lake requires exactly one dedicated /lake named-volume mount")
        config = info["Config"]
        if (config.get("Labels") or {}).get("org.migratorybird.role") != "raw-lake":
            raise ValueError("container is not an owned MigratoryBird raw lake")
        if not info["State"]["Running"] or not info["HostConfig"]["ReadonlyRootfs"]:
            raise ValueError("lake must be running with a read-only root filesystem")

    @staticmethod
    def _docker(args: list[str], payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            ["docker", *args],
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            input=payload,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if result.returncode:
            # Do not echo payloads, request metadata or environment credentials.
            raise OSError(f"lake Docker operation failed (exit {result.returncode})")
        return result.stdout

    def put(self, payload: bytes) -> Blob:
        digest = hashlib.sha256(payload).hexdigest()
        self._docker(["exec", "-i", self.container, "sh", "-c", _PUT, "put", digest], payload)
        return Blob(digest, blob_path(digest), len(payload))

    def read(self, content_hash: str) -> bytes:
        path = blob_path(content_hash)
        payload = self._docker(["exec", self.container, "cat", f"/lake/{path}"])
        if hashlib.sha256(payload).hexdigest() != content_hash:
            raise ValueError("raw object content hash mismatch")
        return payload

    def inventory(self) -> dict[str, tuple[int, str]]:
        output = self._docker(["exec", self.container, "sh", "-c", _INVENTORY])
        return {
            path: (int(size), digest)
            for path, size, digest in (line.split("\t") for line in output.decode().splitlines())
        }

    def uri(self, content_hash: str) -> str:
        return f"docker-volume://{self.volume}/{blob_path(content_hash)}"
