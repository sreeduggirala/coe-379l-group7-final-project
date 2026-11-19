import responses

from fable_macro.ingest import congress

_LIST_URL = f"{congress.CONGRESS_BASE}/bill"
_HR1_URL = f"{congress.CONGRESS_BASE}/bill/119/hr/1"
_SRES_URL = f"{congress.CONGRESS_BASE}/bill/119/sres/829"

_POLICY_AREAS = ["Economics and Public Finance", "Finance and Financial Sector"]


@responses.activate
def test_fetch_recent_bills_filters_by_policy_area_allowlist():
    responses.add(
        responses.GET,
        _LIST_URL,
        json={
            "bills": [
                {"congress": 119, "type": "HR", "number": "1"},
                {"congress": 119, "type": "SRES", "number": "829"},
            ]
        },
        status=200,
    )
    responses.add(
        responses.GET,
        _HR1_URL,
        json={
            "bill": {
                "congress": 119,
                "type": "HR",
                "number": "1",
                "title": "One Big Beautiful Bill Act",
                "policyArea": {"name": "Economics and Public Finance"},
                "legislationUrl": "https://www.congress.gov/bill/119th-congress/house-bill/1",
                "updateDate": "2026-08-01T12:00:00Z",
                "latestAction": {"text": "Became Public Law"},
            }
        },
        status=200,
    )
    responses.add(
        responses.GET,
        _SRES_URL,
        json={
            "bill": {
                "congress": 119,
                "type": "SRES",
                "number": "829",
                "title": "A resolution on Venezuela",
                "policyArea": None,
                "legislationUrl": "https://www.congress.gov/bill/119th-congress/senate-resolution/829",
                "updateDate": "2026-08-04T09:00:00Z",
                "latestAction": {"text": "Referred to committee"},
            }
        },
        status=200,
    )

    df = congress.fetch_recent_bills("FAKE_KEY", _POLICY_AREAS, max_bills=2)

    # SRES 829 has no policyArea -- filtered out; only HR 1 survives.
    assert len(df) == 1
    row = df.iloc[0]
    assert row["title"] == "[Economics and Public Finance] Became Public Law: One Big Beautiful Bill Act"
    assert row["link"] == "https://www.congress.gov/bill/119th-congress/house-bill/1"
    assert row["source"] == "congress_gov"


def test_fetch_all_configured_skips_gracefully_without_key(monkeypatch):
    monkeypatch.delenv("CONGRESS_API_KEY", raising=False)
    df = congress.fetch_all_configured()
    assert df.empty
