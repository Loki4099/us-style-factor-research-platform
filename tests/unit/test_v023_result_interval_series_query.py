from datetime import date

from style_rotation.api.query import _v023_interval_series_points


def test_interval_series_slices_before_normalization_and_drawdown() -> None:
    document = {
        "net_path": [
            {"session_date": "2022-01-03", "normalized_value": "2"},
            {"session_date": "2022-01-04", "normalized_value": "1.8"},
            {"session_date": "2022-01-05", "normalized_value": "1.98"},
        ],
        "benchmark_net_path": [
            {"session_date": "2022-01-03", "normalized_value": "1.5"},
            {"session_date": "2022-01-04", "normalized_value": "1.65"},
            {"session_date": "2022-01-05", "normalized_value": "1.8"},
        ],
    }

    points = _v023_interval_series_points(
        document,
        resolved_start=date(2022, 1, 4),
        resolved_end=date(2022, 1, 5),
        normalization_nav_date=date(2022, 1, 3),
    )

    assert [point["session_date"] for point in points] == [
        date(2022, 1, 4),
        date(2022, 1, 5),
    ]
    assert points[0]["strategy_nav"] == "0.9"
    assert points[0]["benchmark_nav"] == "1.1"
    assert points[0]["drawdown"] == "-0.1"
    assert points[1]["strategy_nav"] == "0.99"
    assert points[1]["drawdown"] == "-0.01"
