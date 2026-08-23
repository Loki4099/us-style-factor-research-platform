from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import bindparam, text

from style_rotation.config.settings import get_settings
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.persistence.session import create_postgres_engine

_OBJECT_NAME = re.compile(r"([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,19})")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Append-only promotion of DB-verified v0.23 Payload Objects"
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--destination-root", type=Path, required=True)
    parser.add_argument("--evidence-output", type=Path, required=True)
    args = parser.parse_args()
    source = (args.source_root / "sha256").resolve()
    destination = (args.destination_root / "sha256").resolve()
    files = tuple(sorted(path for path in source.iterdir() if path.is_file()))
    parsed: dict[str, tuple[Path, str, int]] = {}
    for path in files:
        match = _OBJECT_NAME.fullmatch(path.name)
        if match is None:
            raise ValueError(f"payload_promotion_filename_invalid:{path.name}")
        content = path.read_bytes()
        observed = hashlib.sha256(content).hexdigest()
        if observed != match.group(1):
            raise ValueError(f"payload_promotion_source_hash_mismatch:{path.name}")
        parsed[observed] = (path, match.group(2), len(content))
    if not parsed:
        raise ValueError("payload_promotion_source_empty")
    engine = create_postgres_engine(get_settings().database_url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT object_content_hash,storage_uri,byte_size,object_state,
                           verification_status,verified_at
                      FROM data.payload_object
                     WHERE object_content_hash IN :hashes
                    """
                ).bindparams(bindparam("hashes", expanding=True)),
                {"hashes": tuple(parsed)},
            ).mappings().all()
    finally:
        engine.dispose()
    by_hash = {str(row["object_content_hash"]): row for row in rows}
    if set(by_hash) != set(parsed):
        missing = sorted(set(parsed).difference(by_hash))
        raise ValueError(f"payload_promotion_db_identity_missing:{missing[0]}")
    destination.mkdir(parents=True, exist_ok=True)
    promoted: list[str] = []
    skipped: list[str] = []
    for content_hash, (source_path, extension, byte_size) in sorted(parsed.items()):
        row = by_hash[content_hash]
        expected_uri = f"payload-object://sha256/{content_hash}.{extension}"
        if not (
            row["storage_uri"] == expected_uri
            and int(row["byte_size"]) == byte_size
            and row["object_state"] == "published"
            and row["verification_status"] == "verified"
            and row["verified_at"] is not None
        ):
            raise ValueError(f"payload_promotion_db_proof_invalid:{content_hash}")
        target = destination / source_path.name
        if target.exists():
            target_bytes = target.read_bytes()
            if (
                len(target_bytes) != byte_size
                or hashlib.sha256(target_bytes).hexdigest() != content_hash
            ):
                raise ValueError(f"payload_promotion_destination_conflict:{content_hash}")
            skipped.append(content_hash)
            continue
        temporary_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix=".v023-promotion-", dir=destination, delete=False
            ) as temporary:
                temporary_name = temporary.name
                temporary.write(source_path.read_bytes())
                temporary.flush()
                os.fsync(temporary.fileno())
            temporary_path = Path(temporary_name)
            temporary_bytes = temporary_path.read_bytes()
            if hashlib.sha256(temporary_bytes).hexdigest() != content_hash:
                raise ValueError(f"payload_promotion_temporary_hash_mismatch:{content_hash}")
            try:
                os.link(temporary_path, target)
            except FileExistsError:
                target_bytes = target.read_bytes()
                if hashlib.sha256(target_bytes).hexdigest() != content_hash:
                    raise ValueError(
                        f"payload_promotion_destination_conflict:{content_hash}"
                    ) from None
                skipped.append(content_hash)
            else:
                promoted.append(content_hash)
        finally:
            if temporary_name is not None:
                Path(temporary_name).unlink(missing_ok=True)
    evidence = {
        "contract_version": "v0.23.verified_payload_promotion.v1",
        "usage_scope": "personal_job_search_internal_research_only",
        "source_root": str(args.source_root.resolve()),
        "destination_root": str(args.destination_root.resolve()),
        "verified_at": datetime.now(UTC).isoformat(),
        "source_object_count": len(parsed),
        "promoted_object_count": len(promoted),
        "already_present_object_count": len(skipped),
        "promoted_content_hashes": promoted,
        "already_present_content_hashes": skipped,
    }
    evidence["evidence_fingerprint"] = sha256_hexdigest(evidence)
    args.evidence_output.parent.mkdir(parents=True, exist_ok=True)
    args.evidence_output.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(evidence, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
