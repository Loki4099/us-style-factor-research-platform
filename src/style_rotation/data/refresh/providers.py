from __future__ import annotations

from datetime import timedelta
from typing import cast

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.etf.acquisition import (
    CapturedRaw,
    CapturingYFinanceAdapter,
    DirectYahooChartAdapter,
)
from style_rotation.data.providers.snapshots import (
    FredCsvSnapshotAdapter,
    RawFetch,
    YahooYFinanceSnapshotAdapter,
)
from style_rotation.data.refresh.planning import (
    DailySeriesProvider,
    ProviderFetchRequest,
    ProviderRawResponse,
)


class YahooDailySeriesProvider:
    provider_key = "yahoo_yfinance"

    def __init__(
        self,
        adapter: (
            YahooYFinanceSnapshotAdapter
            | CapturingYFinanceAdapter
            | DirectYahooChartAdapter
            | None
        ) = None,
    ) -> None:
        # Daily revisions publish the actually installed wrapper version in the
        # provider contract. The historical exact20 WP1 adapter keeps its strict
        # 1.5.2 default and therefore remains immutable.
        self._adapter = adapter or CapturingYFinanceAdapter(required_wrapper_version=None)
        self.contract_fingerprint = sha256_hexdigest(
            {
                "provider": self.provider_key,
                "adapter": type(self._adapter).__name__,
                "wrapper_version": getattr(self._adapter, "wrapper_version", None),
                "range_semantics": "start_inclusive_end_exclusive",
                "payload_semantics": "exact_yahoo_chart_response_with_actions",
            }
        )

    def fetch(self, request: ProviderFetchRequest) -> ProviderRawResponse:
        fetched = self._adapter.fetch(
            request.provider_symbol, request.start, request.end_exclusive
        )
        if isinstance(fetched, CapturedRaw):
            return ProviderRawResponse(
                payload=fetched.payload,
                requested_at=fetched.requested_at,
                fetched_at=fetched.fetched_at,
                as_of_at=fetched.fetched_at,
                response_metadata={
                    "media_type": "application/json",
                    "adapter": "CapturingYFinanceAdapter",
                    "final_url": fetched.final_url,
                    "status_code": fetched.status_code,
                    "headers": fetched.response_headers,
                    "row_count": fetched.row_count,
                    "first_date": fetched.first_date,
                    "last_date": fetched.last_date,
                    "actions": fetched.actions,
                    "http_responses": list(fetched.http_responses),
                    "refresh_request_fingerprint": request.request_fingerprint,
                },
                parser_version="yahoo-chart-v8-raw-audit-v1",
            )
        return _response(fetched, request=request)


class FredDailySeriesProvider:
    provider_key = "fred_csv"

    def __init__(self, adapter: FredCsvSnapshotAdapter) -> None:
        self._adapter = adapter
        self.contract_fingerprint = sha256_hexdigest(
            {
                "provider": self.provider_key,
                "adapter": "FredCsvSnapshotAdapter",
                "range_semantics": "start_end_inclusive",
                "availability": "provider_observation_asof",
            }
        )

    def fetch(self, request: ProviderFetchRequest) -> ProviderRawResponse:
        return _response(
            self._adapter.fetch(
                request.provider_symbol,
                request.start,
                request.end_exclusive - timedelta(days=1),
            ),
            request=request,
        )


class DailySeriesProviderRegistry:
    def __init__(self, providers: tuple[DailySeriesProvider, ...]) -> None:
        by_key = {item.provider_key: item for item in providers}
        if not by_key or len(by_key) != len(providers):
            raise ValueError("daily provider registry requires unique providers")
        self._providers = by_key

    def provider(self, provider_key: str) -> DailySeriesProvider:
        try:
            return self._providers[provider_key]
        except KeyError as error:
            raise LookupError(f"daily provider is not configured: {provider_key}") from error


def _response(
    fetched: RawFetch, *, request: ProviderFetchRequest
) -> ProviderRawResponse:
    metadata = {
        **fetched.response_metadata,
        "media_type": fetched.media_type,
        "request_parameters": fetched.request_parameters,
        "refresh_request_fingerprint": request.request_fingerprint,
    }
    return ProviderRawResponse(
        payload=fetched.payload,
        requested_at=fetched.requested_at,
        fetched_at=fetched.fetched_at,
        as_of_at=fetched.as_of_at,
        response_metadata=cast(dict[str, object], metadata),
        parser_version=str(metadata.get("adapter", "provider-raw-v1")),
    )
