"""Raw-first adapters and snapshot persistence for the existing publication pipeline."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
from curl_cffi.requests import Session
from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.providers import capture_http
from style_rotation.data.ingestion.repository import IngestionRepository
from style_rotation.data.providers.snapshots import RawFetch
from style_rotation.data.refresh.planning import ProviderRawResponse
from style_rotation.data.refresh.raw_snapshot import DailyRawSnapshotPublication


class LakeSnapshots:
    def __init__(self, repo: IngestionRepository) -> None:
        self.repo = repo

    def reuse_exact(self, *, provider_key: Any, request: Any) -> Any:
        # A successful HTTP response may still be stale. Never cache it indefinitely.
        with self.repo.transaction() as c:
            row = (
                c.execute(
                    text("""SELECT s.* FROM data.source_snapshot s
                JOIN data.source_snapshot_blob b ON b.snapshot_id=s.snapshot_id
                WHERE s.subject_key=:subject AND s.request_parameters->>'request_fingerprint'=:fp
                AND s.response_metadata->>'provider_key'=:provider
                AND (s.fetched_at>now()-interval '5 minutes' OR
                    (s.fetched_at>now()-interval '24 hours' AND EXISTS (
                      SELECT 1 FROM data.market_observation_revision f
                      WHERE f.listing_sid=CAST(:subject AS uuid)
                        AND f.source_snapshot_id=s.snapshot_id AND f.session_date=:target)))
                ORDER BY s.fetched_at DESC LIMIT 1"""),
                    dict(
                        subject=request.subject_key,
                        fp=request.request_fingerprint,
                        provider=provider_key,
                        target=request.end_exclusive - timedelta(days=1),
                    ),
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        payload = self.repo.lake.read(row["content_hash"])
        response = ProviderRawResponse(
            payload=payload,
            requested_at=row["requested_at"],
            fetched_at=row["fetched_at"],
            as_of_at=row["as_of_at"],
            response_metadata=row["response_metadata"],
            parser_version=row["response_metadata"]["parser_version"],
        )
        return DailyRawSnapshotPublication(
            row["snapshot_id"], row["artifact_id"], row["content_hash"], row["object_uri"], True
        ), response

    def publish(
        self,
        *,
        run_id: Any,
        provider_key: Any,
        request: Any,
        response: Any,
        scope_artifact_id: Any,
        subject_identity: Any = "listing_sid",
    ) -> Any:
        raw = RawFetch(
            response.requested_at,
            response.fetched_at,
            response.as_of_at,
            str(response.response_metadata.get("media_type", "application/json")),
            dict(
                provider_symbol=request.provider_symbol,
                start=str(request.start),
                end_exclusive=str(request.end_exclusive),
                request_fingerprint=request.request_fingerprint,
            ),
            {
                **response.response_metadata,
                "provider_key": provider_key,
                "parser_version": response.parser_version,
            },
            response.payload,
        )
        identity = uuid.uuid5(
            uuid.NAMESPACE_URL,
            sha256_hexdigest(
                dict(
                    provider=provider_key,
                    request=request.request_fingerprint,
                    fetched=response.fetched_at,
                    payload=hashlib.sha256(response.payload).hexdigest(),
                )
            ),
        )
        sid = self.repo.capture(
            raw,
            series_key=provider_key + ".daily",
            subject_key=request.subject_key,
            observation_id=identity,
        )
        with self.repo.transaction() as c:
            row = c.execute(
                text(
                    "SELECT artifact_id,content_hash,object_uri FROM data.source_snapshot "
                    "WHERE snapshot_id=:id"
                ),
                {"id": sid},
            ).one()
            c.execute(
                text("""INSERT INTO lineage.artifact_dependency
                (artifact_dependency_id,artifact_id,depends_on_artifact_id,role,ordinal)
                VALUES (:id,:artifact,:scope,'refresh_scope',0) ON CONFLICT DO NOTHING"""),
                dict(
                    id=uuid.uuid5(sid, "scope"), artifact=row.artifact_id, scope=scope_artifact_id
                ),
            )
        return DailyRawSnapshotPublication(
            sid, row.artifact_id, row.content_hash, row.object_uri, False
        )


class RawFirstProvider:
    def __init__(self, repo: IngestionRepository, market: str) -> None:
        self.repo, self.market = repo, market
        self.provider_key = "akshare_sina" if market == "CN" else "yahoo_yfinance"
        self.contract_fingerprint = sha256_hexdigest(
            dict(provider=self.provider_key, adapter="raw-first-v030-2")
        )
        self.lock = threading.Lock()
        self.last = 0.0

    def _budget(self) -> None:
        with self.lock:
            delay = max(0, 0.5 - (time.monotonic() - self.last))
            if delay:
                time.sleep(delay)
            self.last = time.monotonic()

    def fetch(self, request: Any) -> Any:
        self._budget()
        if self.market == "CN":
            return self._sina(request)

        def stamp(d: Any) -> int:
            return int(datetime.combine(d, datetime.min.time(), tzinfo=UTC).timestamp())

        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(request.provider_symbol)}"
            f"?period1={stamp(request.start)}&period2={stamp(request.end_exclusive)}&interval=1d"
            "&events=div%2Csplits%2CcapitalGains&includeAdjustedClose=true"
        )
        with Session(impersonate="chrome") as client:
            sid, raw, status = capture_http(
                self.repo,
                client=client,
                url=url,
                series_key="yahoo.chart.endpoint",
                subject_key=request.subject_key,
            )
        if status != 200:
            raise ValueError(f"yahoo_http_{status}:raw_snapshot={sid}")
        return ProviderRawResponse(
            payload=raw.payload,
            requested_at=raw.requested_at,
            fetched_at=raw.fetched_at,
            as_of_at=raw.as_of_at,
            response_metadata={"media_type": raw.media_type, "endpoint_snapshot_id": str(sid)},
            parser_version="yahoo-chart-v1",
        )

    def _sina(self, request: Any) -> Any:
        symbol = request.provider_symbol.lower()
        responses = {}
        times = []
        with httpx.Client(
            follow_redirects=True, headers={"User-Agent": "MigratoryBird/0.30"}
        ) as client:
            for role, suffix in [("history", "hisdata_klc2/klc_kl.js"), ("actions", "hfq.js")]:
                url = f"https://finance.sina.com.cn/realstock/company/{symbol}/{suffix}"
                sid, raw, status = capture_http(
                    self.repo,
                    client=client,
                    url=url,
                    series_key="sina." + role,
                    subject_key=request.subject_key,
                )
                if status != 200:
                    raise ValueError(f"sina_http_{status}:raw_snapshot={sid}")
                times.append(raw)
                responses[role] = {
                    "url": url,
                    "status_code": status,
                    "payload_sha256": hashlib.sha256(raw.payload).hexdigest(),
                    "payload_base64": base64.b64encode(raw.payload).decode(),
                    "snapshot_id": str(sid),
                }
        with httpx.Client(
            follow_redirects=True, headers={"User-Agent": "MigratoryBird/0.30"}
        ) as client:
            url = (
                "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_data=/"
                f"CN_MarketDataService.getKLineData?symbol={symbol}&scale=240&ma=no&datalen=40"
            )
            sid, raw, status = capture_http(
                self.repo,
                client=client,
                url=url,
                series_key="sina.recent_daily",
                subject_key=request.subject_key,
            )
            if status != 200:
                raise ValueError(f"sina_recent_http_{status}:raw_snapshot={sid}")
            times.append(raw)
            responses["recent"] = {
                "url": url,
                "status_code": status,
                "payload_sha256": hashlib.sha256(raw.payload).hexdigest(),
                "payload_base64": base64.b64encode(raw.payload).decode(),
                "snapshot_id": str(sid),
            }
        payload = json.dumps(
            {
                "schema_version": "migratory_bird.akshare_sina_etf_snapshot.v1",
                "provider_symbol": symbol,
                "responses": responses,
            },
            sort_keys=True,
        ).encode()
        return ProviderRawResponse(
            payload=payload,
            requested_at=times[0].requested_at,
            fetched_at=times[-1].fetched_at,
            as_of_at=times[-1].as_of_at,
            response_metadata={"media_type": "application/json"},
            parser_version="akshare-sina-etf-history-recent-hfq-v2",
        )
