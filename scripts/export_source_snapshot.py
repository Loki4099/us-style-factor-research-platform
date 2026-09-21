"""Export the latest tracked source without local runtime data or credentials."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    names = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=root
    ).decode("utf-8").split("\0")
    excluded = ("reports/", "v0.26/inventory/", "deployment/", "evidence/")
    selected = [
        name for name in names
        if name and not name.startswith(excluded)
        and (root / name).is_file()
        and not (Path(name).name.startswith(".env") and Path(name).name != ".env.example")
    ]
    destination = args.destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / "MigratoryBird-latest-source.zip"
    temporary = target.with_suffix(".zip.tmp")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=root))
    with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
        for name in selected:
            archive.write(root / name, name)
        archive.writestr("SOURCE-INDEX.json", json.dumps({
            "commit": head, "working_tree_dirty": dirty,
            "file_count": len(selected), "excluded_prefixes": excluded,
            "purpose": "Source snapshot only; runtime data and machine configuration excluded.",
        }, indent=2))
    with ZipFile(temporary) as archive:
        if archive.testzip() is not None:
            raise ValueError("source_archive_integrity_failed")
    temporary.replace(target)
    print(json.dumps({"file_count": len(selected), "bytes": target.stat().st_size}))


if __name__ == "__main__":
    main()
