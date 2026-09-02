from __future__ import annotations

import argparse
import json
import uuid
from typing import Any

from sqlalchemy import text

from style_rotation.config.settings import get_settings
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.defense_configuration import DraftDefenseConfiguration
from style_rotation.runtime.draft_service import GraphDraftService
from style_rotation.runtime.workspace_view import representative_workspace_service

_MIGRATION_KEY = "v0.23-unified-defense-configuration-v1"


def _canonical_configuration(intent: dict[str, Any]) -> dict[str, object]:
    if "defense_configuration" in intent:
        return DraftDefenseConfiguration.model_validate(
            intent["defense_configuration"]
        ).model_dump(mode="json")
    defense_keys = intent.get("defense_keys", [])
    if not isinstance(defense_keys, list) or len(defense_keys) > 1:
        raise ValueError(
            "legacy_defense_selection_ambiguous: expected zero or one Portfolio Defense"
        )
    return DraftDefenseConfiguration(
        portfolio_defense_key=defense_keys[0] if defense_keys else None,
        position_defense_key=intent.get("position_exit_policy", "NONE"),
    ).model_dump(mode="json")


def migrate(*, apply: bool) -> dict[str, object]:
    engine = create_postgres_engine(get_settings().database_url)
    service = GraphDraftService(engine, representative_workspace_service())
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                """
                SELECT draft.graph_draft_id,draft.researcher_key,draft.status,
                       draft.current_revision,revision.intent_document
                  FROM workspace.v022_graph_draft draft
                  JOIN workspace.v022_graph_draft_revision revision
                    ON revision.graph_draft_id=draft.graph_draft_id
                   AND revision.revision=draft.current_revision
                 ORDER BY draft.updated_at,draft.graph_draft_id
                """
            )
        ).mappings().all()
        inventory_counts = {
            "compiled_research_graphs": int(
                connection.scalar(text("SELECT count(*) FROM workspace.compiled_research_graph"))
                or 0
            ),
            "compiled_strategy_branches": int(
                connection.scalar(
                    text("SELECT count(*) FROM strategy.v022_compiled_strategy_branch")
                )
                or 0
            ),
            "configuration_snapshots": int(
                connection.scalar(
                    text(
                        "SELECT count(*) FROM experiment.v022_research_configuration_snapshot"
                    )
                )
                or 0
            ),
            "result_evidence_snapshots": int(
                connection.scalar(
                    text("SELECT count(*) FROM experiment.v022_result_evidence_snapshot")
                )
                or 0
            ),
            "product_execution_versions": int(
                connection.scalar(text("SELECT count(*) FROM product.v022_execution_version"))
                or 0
            ),
        }
        position_catalog_present = bool(
            connection.scalar(
                text(
                    "SELECT to_regclass('defense.v023_position_defense_policy_version') "
                    "IS NOT NULL"
                )
            )
        )
        canonical_binding_verification = (
            {
                "position_policy_versions": int(
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM "
                            "defense.v023_position_defense_policy_version"
                        )
                    )
                    or 0
                ),
                "compiled_branches_without_position_identity": int(
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM strategy.v022_compiled_strategy_branch "
                            "WHERE position_defense_version_id IS NULL"
                        )
                    )
                    or 0
                ),
            }
            if position_catalog_present
            else None
        )

    report: list[dict[str, object]] = []
    blocked: list[str] = []
    for row in rows:
        intent = dict(row["intent_document"])
        canonical = _canonical_configuration(intent)
        already_canonical = (
            intent.get("defense_configuration") == canonical
            and "defense_keys" not in intent
            and "position_exit_policy" not in intent
        )
        item: dict[str, object] = {
            "graph_draft_id": str(row["graph_draft_id"]),
            "status": str(row["status"]),
            "source_revision": int(row["current_revision"]),
            "defense_configuration": canonical,
            "action": "none" if already_canonical else "append_revision",
        }
        if not already_canonical and row["status"] != "draft":
            if canonical["position_defense_key"] != "NONE":
                item["action"] = "blocked_locked_non_none_draft"
                blocked.append(str(row["graph_draft_id"]))
            else:
                item["action"] = (
                    "historical_only_position_none_bound_by_compiled_branch_migration"
                )
        elif apply and not already_canonical:
            idempotency_key = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{_MIGRATION_KEY}:{row['graph_draft_id']}:{row['current_revision']}",
            )
            next_intent = {
                key: value
                for key, value in intent.items()
                if key not in {"defense_keys", "position_exit_policy"}
            }
            next_intent["defense_configuration"] = canonical
            event = {"defense_configuration": canonical}
            request = {
                "expected_revision": int(row["current_revision"]),
                "event_type": "set_defense_configuration",
                "event": event,
            }
            with engine.begin() as connection:
                snapshot = service._get(
                    connection, row["graph_draft_id"], lock=True
                )
                if snapshot.revision != int(row["current_revision"]):
                    raise RuntimeError("canonical_migration_revision_changed")
                research_round = service._require_active_research_round(
                    connection,
                    snapshot.graph_draft_id,
                    snapshot.revision,
                    lock=True,
                )
                derived = service._derive(next_intent, snapshot.asset_context)
                target_revision = snapshot.revision + 1
                service._insert_revision(
                    connection,
                    snapshot.graph_draft_id,
                    target_revision,
                    snapshot.catalog_release_id,
                    next_intent,
                    derived,
                    snapshot.asset_context,
                    snapshot.resolved_data_binding,
                    str(row["researcher_key"]),
                    research_round_id=research_round["research_round_id"],
                )
                connection.execute(
                    text(
                        "UPDATE workspace.v022_graph_draft SET "
                        "current_revision=:revision,last_compiled_research_graph_id=NULL,"
                        "last_compile_command_result_id=NULL,updated_at=now() "
                        "WHERE graph_draft_id=:draft"
                    ),
                    {
                        "revision": target_revision,
                        "draft": snapshot.graph_draft_id,
                    },
                )
                service._insert_event(
                    connection,
                    snapshot.graph_draft_id,
                    snapshot.revision,
                    target_revision,
                    str(row["researcher_key"]),
                    idempotency_key,
                    sha256_hexdigest(request),
                    "set_defense_configuration",
                    event,
                    applied=True,
                )
            item["target_revision"] = target_revision
            item["applied"] = True
        report.append(item)

    if blocked and apply:
        raise RuntimeError(
            "locked_legacy_drafts_require_user_decision:" + ",".join(blocked)
        )
    if apply:
        with engine.connect() as connection:
            remaining = int(
                connection.scalar(
                    text(
                        """
                        SELECT count(*)
                          FROM workspace.v022_graph_draft draft
                          JOIN workspace.v022_graph_draft_revision revision
                            ON revision.graph_draft_id=draft.graph_draft_id
                           AND revision.revision=draft.current_revision
                         WHERE draft.status='draft'
                           AND (
                             NOT (revision.intent_document ? 'defense_configuration')
                             OR revision.intent_document ? 'defense_keys'
                             OR revision.intent_document ? 'position_exit_policy'
                           )
                        """
                    )
                )
                or 0
            )
        if remaining:
            raise RuntimeError("canonical_migration_verify_failed")
    return {
        "mode": "apply" if apply else "dry_run",
        "drafts": report,
        "inventory_counts": inventory_counts,
        "canonical_binding_verification": canonical_binding_verification,
        "blocked_locked_draft_ids": blocked,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(migrate(apply=args.apply), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
