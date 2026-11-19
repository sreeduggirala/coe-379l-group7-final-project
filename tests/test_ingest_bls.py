import responses

from fable_macro.ingest import bls


@responses.activate
def test_fetch_series_skips_suppressed_values_and_annual_period():
    responses.add(
        responses.POST,
        bls.BLS_BASE,
        json={
            "status": "REQUEST_SUCCEEDED",
            "Results": {
                "series": [
                    {
                        "seriesID": "CUUR0000SA0",
                        "data": [
                            {"year": "2026", "period": "M06", "value": "333.952"},
                            {"year": "2026", "period": "M13", "value": "330.000"},  # annual avg
                            {"year": "2026", "period": "M05", "value": "-"},  # suppressed
                        ],
                    }
                ]
            },
        },
        status=200,
    )

    df = bls.fetch_series("CUUR0000SA0", 2026, 2026)

    assert len(df) == 1
    assert df.iloc[0]["obs_date"] == "2026-06-01"
    assert df.iloc[0]["value"] == 333.952
    assert df.iloc[0]["series_id"] == "BLS:CUUR0000SA0"


@responses.activate
def test_fetch_series_returns_empty_on_failed_status():
    responses.add(
        responses.POST,
        bls.BLS_BASE,
        json={"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold reached"]},
        status=200,
    )

    df = bls.fetch_series("CUUR0000SA0", 2026, 2026)
    assert df.empty
