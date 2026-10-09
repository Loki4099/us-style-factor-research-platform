from datetime import UTC, date, datetime

import pandas as pd
import pytest

from style_rotation.data.references import VixAvailabilityPending, parse_cboe_vix_payload
from style_rotation.runtime.task_policy import maintenance_policy

PAYLOAD = b"DATE,OPEN,HIGH,LOW,CLOSE\n10/02/2026,20,23,19,22\n10/05/2026,21,24,20,23\n"


def parse(at, payload=PAYLOAD, start=date(2026, 10, 2), **kwargs):
    return parse_cboe_vix_payload(
        payload,
        start=start,
        end=date(2026, 10, 5),
        source_as_of_at=datetime.fromisoformat(at),
        **kwargs,
    )


def test_partial_capture_preserves_known_time_and_reports_deferred_tail():
    frame = parse("2026-10-06T01:40:00+00:00", available_only=True)
    assert frame.close_reference.tolist() == [22]
    assert frame.known_at.iloc[0] == pd.Timestamp("2026-10-03T04:00:00Z")
    assert frame.attrs["availability_partition"] == {
        "deferred_rows": 1,
        "next_available_at": "2026-10-06T04:00:00+00:00",
    }


def test_strict_parser_remains_strict():
    with pytest.raises(ValueError, match="unavailable_sessions"):
        parse("2026-10-06T01:40:00+00:00")


def test_new_capture_at_availability_includes_tail_without_changing_history():
    early = parse("2026-10-06T01:40:00+00:00", available_only=True)
    mature = parse("2026-10-06T04:00:00+00:00", available_only=True)
    assert mature.close_reference.tolist() == [22, 23]
    assert mature.known_at.iloc[0] == early.known_at.iloc[0]
    assert mature.known_at.iloc[1] == pd.Timestamp("2026-10-06T04:00:00Z")
    assert mature.attrs["availability_partition"]["deferred_rows"] == 0
    # Replaying the original capture later does not pretend it was captured later.
    assert len(parse("2026-10-06T01:40:00+00:00", available_only=True)) == 1


def test_no_mature_rows_does_not_publish_an_empty_package():
    with pytest.raises(VixAvailabilityPending) as caught:
        parse("2026-10-06T01:40:00+00:00", start=date(2026, 10, 5), available_only=True)
    assert caught.value.retry_at == datetime(2026, 10, 6, 4, tzinfo=UTC)
    assert caught.value.publication == {}


@pytest.mark.parametrize(
    "payload",
    [
        PAYLOAD.replace(b"21,24,20,23", b"21,24,20,99"),
        PAYLOAD.replace(b"21,24,20,23", b"21,24,20,NaN"),
        PAYLOAD + b"10/05/2026,21,24,20,23\n",
    ],
)
def test_partition_does_not_hide_bad_tail_quality(payload):
    with pytest.raises(ValueError):
        parse("2026-10-06T01:40:00+00:00", payload, available_only=True)


def test_policy_is_explicit_and_scoped_not_restart_or_wall_clock_dependent():
    assert maintenance_policy("refresh", "vix") == "vix_mature_publication_v2"
    assert maintenance_policy("research", "us_stock_sp500")
    assert maintenance_policy("refresh", "cn_etf_industry6") is None
    assert maintenance_policy("recommend", "sp500_mom12_7_ridge_h5_defense") is None


def test_prepared_package_reports_actual_coverage_and_waiting_rows(tmp_path):
    import hashlib
    import json
    from scripts.prepare_v026_vix_reference import prepare
    from style_rotation.data.providers.cboe import VIX_HISTORY_URL

    raw = tmp_path / "source.csv"
    raw.write_bytes(PAYLOAD)
    raw.with_suffix(".json").write_text(
        json.dumps(
            dict(
                url=VIX_HISTORY_URL,
                sha256=hashlib.sha256(PAYLOAD).hexdigest(),
                fetched_at="2026-10-06T01:40:00+00:00",
                byte_count=len(PAYLOAD),
            )
        )
    )
    result = prepare(raw, start=date(2026, 10, 2), end=date(2026, 10, 5), output=tmp_path)
    assert result["coverage_end"] == "2026-10-02"
    assert result["rows"] == 1
    assert result["availability_partition"]["deferred_rows"] == 1
    assert result["quality"]["blocker_count"] == 0
