"""Read-only comparison of all application tables after a real pg_restore."""

import hashlib
import json
from pathlib import Path

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]


def snapshot(url):
    engine = create_engine(url)
    result = {}
    with engine.connect() as connection:
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        tables = connection.execute(
            text("""SELECT table_schema,table_name
          FROM information_schema.tables WHERE table_schema NOT IN
          ('pg_catalog','information_schema') AND table_type='BASE TABLE'
          ORDER BY table_schema,table_name""")
        ).all()
        for schema, table in tables:
            name = f'"{schema}"."{table}"'
            hashes = sorted(
                hashlib.sha256(
                    json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                for row in connection.execute(
                    text(f"SELECT row_to_json(t) FROM {name} t")
                ).scalars()
            )
            result[f"{schema}.{table}"] = {
                "rows": len(hashes),
                "sha256": hashlib.sha256("\n".join(hashes).encode()).hexdigest(),
            }
    engine.dispose()
    return result


def main():
    activation = json.loads((ROOT / "deployment/active-runtime.json").read_bytes())
    url = activation["database_url"]
    restored = url.rsplit("/", 1)[0] + "/style_rotation_restore_check_20260918"
    original = snapshot(url)
    recovered = snapshot(restored)
    assert original == recovered, "restored database differs"
    report = {
        "status": "passed",
        "tables": original,
        "restore_database": "style_rotation_restore_check_20260918",
    }
    (ROOT / "reports/v0.25/cleanup-database-restore-check.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "status": "passed",
                "tables": len(original),
                "rows": sum(t["rows"] for t in original.values()),
            }
        )
    )


if __name__ == "__main__":
    main()
