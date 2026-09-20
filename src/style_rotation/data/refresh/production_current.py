"""Operational boundary that makes a production Asset Pool current before use."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol, cast

from style_rotation.data.production import PRODUCTION_LANES, ProductionLane


class ProductionCurrentRefreshError(RuntimeError):
    """A production-current lane could not be brought to its safe market close."""


@dataclass(frozen=True, slots=True)
class ProductionCurrentRefreshResult:
    lane: ProductionLane
    activation_channel: str
    target_session: str
    status: str
    head_generation: int
    network_request_count: int


class ProductionCurrentRefreshBoundary(Protocol):
    def ensure_current(
        self,
        activation_channel: str,
    ) -> ProductionCurrentRefreshResult: ...


@dataclass(frozen=True, slots=True)
class ProductionCurrentRefreshCommand:
    """Invoke the canonical refresh pipeline; never reproduce its data rules here."""

    project_root: Path
    database_url: str
    object_root: Path
    timeout_seconds: float = 1800.0
    max_workers: int = 8
    history_start_session: date | None = None
    refresh_vix_reference: bool = False

    def ensure_current(
        self,
        activation_channel: str,
    ) -> ProductionCurrentRefreshResult:
        lane_key = _lane_for_activation_channel(activation_channel)
        benchmark_channel = {
            "us_stock_sp500": "production_us_etf_exact20",
            "cn_etf_industry6": "production_cn_etf_style9_plus_star1",
        }.get(lane_key)
        if benchmark_channel is not None:
            self.ensure_current(benchmark_channel)
        script = self.project_root.resolve() / "scripts" / "refresh_v024_production_asset_pool.py"
        if not script.is_file():
            raise ProductionCurrentRefreshError("production_refresh_entrypoint_is_absent")
        command: tuple[str, ...] = (
            sys.executable,
            str(script),
            "--database-url",
            self.database_url,
            "--lane",
            lane_key,
            "--object-root",
            str(self.object_root.resolve()),
            "--max-workers",
            str(self.max_workers),
        )
        if self.history_start_session is not None:
            command += ("--history-start", self.history_start_session.isoformat())
        try:
            completed = subprocess.run(
                command,
                cwd=self.project_root.resolve(),
                capture_output=True,
                check=False,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                text=True,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired as error:
            raise ProductionCurrentRefreshError("production_refresh_timed_out") from error
        payload = _last_json_object(completed.stdout)
        if completed.returncode != 0:
            logging.getLogger(__name__).error(
                "Production refresh failed for %s: %s",
                lane_key,
                completed.stderr.replace(self.database_url, "[database]")[-6000:],
            )
            status = payload.get("status") if payload is not None else None
            suffix = str(status) if status else "process_failed"
            raise ProductionCurrentRefreshError(f"production_refresh_{suffix}")
        if payload is None:
            raise ProductionCurrentRefreshError("production_refresh_result_is_absent")
        status = str(payload.get("status", ""))
        if status not in {"already_current", "production_asset_pool_active"}:
            raise ProductionCurrentRefreshError("production_refresh_result_is_not_usable")
        if payload.get("activation_channel") != activation_channel:
            raise ProductionCurrentRefreshError("production_refresh_channel_differs")
        reference_requests = 0
        if self.refresh_vix_reference and lane_key == "us_stock_sp500":
            try:
                reference = subprocess.run(
                    (
                        sys.executable,
                        str(self.project_root / "scripts" / "refresh_v026_vix_reference.py"),
                        "--database-url",
                        self.database_url,
                        "--data-root",
                        str(self.object_root.parent.resolve()),
                        "--required-end",
                        str(payload["target_session"]),
                    ),
                    cwd=self.project_root.resolve(),
                    capture_output=True,
                    check=False,
                    encoding="utf-8",
                    errors="replace",
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                    text=True,
                    timeout=self.timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                raise ProductionCurrentRefreshError("production_vix_refresh_timed_out") from None
            receipt = _last_json_object(reference.stdout)
            if reference.returncode != 0 or receipt is None:
                raise ProductionCurrentRefreshError("production_vix_refresh_failed")
            if (
                receipt.get("status") != "production_vix_current"
                or receipt.get("target_session") != payload["target_session"]
                or _integer(receipt.get("head_generation")) <= 0
            ):
                raise ProductionCurrentRefreshError("production_vix_refresh_result_invalid")
            reference_requests = 1
            payload["head_generation"] = receipt.get("head_generation")
        return ProductionCurrentRefreshResult(
            lane=lane_key,
            activation_channel=activation_channel,
            target_session=str(payload.get("target_session", "")),
            status=status,
            head_generation=_integer(payload.get("head_generation")),
            network_request_count=_network_request_count(payload) + reference_requests,
        )


def _lane_for_activation_channel(activation_channel: str) -> ProductionLane:
    matches = tuple(
        key
        for key, value in PRODUCTION_LANES.items()
        if value.activation_channel == activation_channel
    )
    if len(matches) != 1:
        raise ProductionCurrentRefreshError("production_refresh_lane_is_not_registered")
    return matches[0]


def _last_json_object(stdout: str) -> dict[str, object] | None:
    for line in reversed(stdout.splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return cast(dict[str, object], value)
    return None


def _network_request_count(payload: dict[str, object]) -> int:
    direct = payload.get("network_request_count")
    if isinstance(direct, int):
        return direct
    refresh = payload.get("refresh")
    if isinstance(refresh, dict):
        requested = refresh.get("requested_subject_count")
        if isinstance(requested, int):
            return requested
    return 0


def _integer(value: object) -> int:
    return value if isinstance(value, int) else 0


__all__ = [
    "ProductionCurrentRefreshBoundary",
    "ProductionCurrentRefreshCommand",
    "ProductionCurrentRefreshError",
    "ProductionCurrentRefreshResult",
]
