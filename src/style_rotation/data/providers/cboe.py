"""Public Cboe VIX daily history, captured as exact response evidence."""

from datetime import UTC, datetime
from urllib.request import Request, urlopen

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.refresh.planning import ProviderFetchRequest, ProviderRawResponse

VIX_HISTORY_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"


class CboeVixDailyProvider:
    provider_key = "cboe_public_csv"
    contract_fingerprint = sha256_hexdigest(
        {
            "provider": provider_key,
            "url": VIX_HISTORY_URL,
            "payload": "exact_full_history_csv",
            "parser": "cboe_vix_daily_v1",
        }
    )

    def fetch(self, request: ProviderFetchRequest) -> ProviderRawResponse:
        if request.subject_key != "vix" or request.provider_symbol != "VIX":
            raise ValueError("cboe_provider_only_supports_vix")
        if request.start >= request.end_exclusive:
            raise ValueError("cboe_request_window_invalid")
        started = datetime.now(UTC)
        with urlopen(
            Request(
                VIX_HISTORY_URL,
                headers={
                    "User-Agent": "MigratoryBird/0.26 internal research",
                },
            ),
            timeout=30,
        ) as response:  # noqa: S310 - fixed official HTTPS endpoint
            payload = response.read()
            status = response.status
        finished = datetime.now(UTC)
        if status != 200 or not payload:
            raise ValueError("cboe_vix_response_empty_or_failed")
        return ProviderRawResponse(
            payload=payload,
            requested_at=started,
            fetched_at=finished,
            as_of_at=finished,
            response_metadata={
                "url": VIX_HISTORY_URL,
                "status": status,
                "media_type": "text/csv",
                "payload_scope": "full_history",
                "refresh_request_fingerprint": request.request_fingerprint,
            },
            parser_version="cboe_vix_daily_v1",
        )
