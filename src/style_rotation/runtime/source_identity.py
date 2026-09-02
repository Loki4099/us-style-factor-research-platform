from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def current_python_source_fingerprint() -> str:
    """Hash every current Python module path and byte content deterministically."""

    source_root = Path(__file__).parents[1].resolve()
    entries = []
    for path in sorted(source_root.rglob("*.py"), key=lambda item: str(item).casefold()):
        relative = path.resolve().relative_to(source_root).as_posix()
        entries.append(f"/{relative}={hashlib.sha256(path.read_bytes()).hexdigest()}")
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
