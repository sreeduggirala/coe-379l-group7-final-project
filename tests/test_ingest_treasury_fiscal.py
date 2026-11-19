import responses

from fable_macro.ingest import treasury_fiscal


@responses.activate
def test_fetch_auction_results_skips_unsettled_and_parses_settled():
    responses.add(
        responses.GET,
        f"{treasury_fiscal.FISCAL_BASE}/v1/accounting/od/auctions_query",
        json={
            "data": [
                {
                    "auction_date": "2026-08-12",
                    "security_term": "10-Year",
                    "cusip": "91282CRF0",
                    "high_yield": "4.123",
                    "bid_to_cover_ratio": "2.45",
                },
                {
                    "auction_date": "2026-08-20",
                    "security_term": "2-Year",
                    "cusip": "912797ZZ9",
                    "high_yield": "null",
                    "bid_to_cover_ratio": "null",
                },
            ]
        },
        status=200,
    )

    df = treasury_fiscal.fetch_auction_results()

    assert set(df["series_id"]) == {
        "TREASURY:AUCTION:10-Year:high_yield",
        "TREASURY:AUCTION:10-Year:bid_to_cover_ratio",
    }
    row = df[df["series_id"] == "TREASURY:AUCTION:10-Year:high_yield"].iloc[0]
    assert row["value"] == 4.123
    assert row["obs_date"] == "2026-08-12"
    assert row["metadata"] == "91282CRF0"
