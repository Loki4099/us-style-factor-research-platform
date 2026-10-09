"""Batch persistence of accepted canonical observations into the unified asset history."""

from __future__ import annotations

import json
import uuid
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.repository import CorporateAction, IngestionRepository, MarketBar


def persist_canonical(
    repo: IngestionRepository, subject: Any, response: Any, publication: Any, frame: Any
) -> None:
    source = "sina_daily_raw_v1" if subject.market_key == "CN" else "yahoo_daily_raw_v1"
    repo.register_source(source, subject.provider_key, "market_daily_bar", "canonical-evidence-v1")
    rows = []
    actions = []
    for item in frame.reset_index().to_dict("records"):
        day = (
            item["session_date"].date()
            if hasattr(item["session_date"], "date")
            else item["session_date"]
        )
        values = {
            field: Decimal(str(item[f"{field}_provider_split_normalized"])).quantize(
                Decimal("0.00000001") if field == "volume" else Decimal("0.000000000000000001"),
                rounding=ROUND_HALF_EVEN,
            )
            for field in ("open", "high", "low", "close", "volume")
        }
        bar = MarketBar(
            subject.listing_sid, day, "provider_split_normalized", subject.currency, **values
        )
        bar.validate()
        rows.append(
            dict(
                id=str(uuid.uuid4()),
                day=str(day),
                **{k: str(v) for k, v in values.items()},
                fingerprint=sha256_hexdigest(bar),
            )
        )
        for field, kind in [
            ("cash_dividend", "cash_dividend"),
            ("capital_gain_distribution", "capital_gain_distribution"),
            ("split_ratio", "split"),
        ]:
            value = Decimal(str(item[field]))
            if value <= 0 or (kind == "split" and value == 1):
                continue
            actions.append(
                CorporateAction(
                    subject.listing_sid,
                    f"{kind}:{day}",
                    kind,
                    day,
                    cash_amount=value if kind != "split" else None,
                    currency=subject.currency if kind != "split" else None,
                    split_ratio=value if kind == "split" else None,
                )
            )
    if len({r["day"] for r in rows}) != len(rows):
        raise ValueError("duplicate canonical asset/session")
    with repo.transaction() as c:
        observed = c.scalar(
            text("SELECT fetched_at FROM data.source_snapshot WHERE snapshot_id=:id"),
            {"id": publication.snapshot_id},
        )
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"{source}:{subject.listing_sid}"},
        )
        c.execute(
            text("""WITH incoming AS (
            SELECT * FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(
             id uuid,day date,open numeric,high numeric,low numeric,close numeric,volume
numeric,fingerprint text)
          ), latest AS (
            SELECT DISTINCT ON (session_date) * FROM data.market_observation_revision
            WHERE listing_sid=:listing AND source_key=:source AND
price_basis='provider_split_normalized'
            ORDER BY session_date,recorded_at DESC,observation_id DESC
          ) INSERT INTO data.market_observation_revision
(observation_id,listing_sid,session_date,interval_key,source_key,source_snapshot_id,price_basis,
currency,open,high,low,close,volume,first_observed_at,parser_version,content_fingerprint,predecessor_id,recorded_at)
          SELECT
i.id,:listing,i.day,'1d',:source,:snapshot,'provider_split_normalized',:currency,
i.open,i.high,i.low,i.close,i.volume,:observed,'canonical-evidence-v1',i.fingerprint,p.observation_id,clock_timestamp()
          FROM incoming i LEFT JOIN latest p ON p.session_date=i.day
          WHERE (p.observation_id IS NULL OR p.content_fingerprint<>i.fingerprint)
            AND (p.first_observed_at IS NULL OR p.first_observed_at<=:observed)
          ON CONFLICT DO NOTHING"""),
            dict(
                rows=json.dumps(rows),
                listing=subject.listing_sid,
                source=source,
                snapshot=publication.snapshot_id,
                currency=subject.currency,
                observed=observed,
            ),
        )
    if actions:
        repo.append_actions(
            tuple(actions),
            source_key=source,
            snapshot_id=publication.snapshot_id,
            parser_version="canonical-actions-v1",
            evidence={
                "coordinate": "accepted existing canonical decoder",
                "rounding": "prices 18 decimals; volume 8 decimals",
            },
        )
