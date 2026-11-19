import responses

from fable_macro.ingest import federal_register


@responses.activate
def test_fetch_documents_prefixes_title_with_matched_agency():
    responses.add(
        responses.GET,
        federal_register.FEDERAL_REGISTER_BASE,
        json={
            "results": [
                {
                    "document_number": "2026-12345",
                    "title": "Notice of OFAC Sanctions Action",
                    "html_url": "https://www.federalregister.gov/documents/2026/07/22/2026-12345/notice",
                    "publication_date": "2026-07-22",
                    "abstract": "OFAC has designated...",
                    "agencies": [
                        {"name": "Homeland Security Department", "slug": "homeland-security-department"},
                        {"name": "Treasury Department", "slug": "treasury-department"},
                    ],
                }
            ]
        },
        status=200,
    )

    df = federal_register.fetch_documents(agencies=["treasury-department"], terms=["sanctions"])

    assert len(df) == 1
    row = df.iloc[0]
    assert row["title"] == "[Treasury Department] Notice of OFAC Sanctions Action"
    assert row["link"] == "https://www.federalregister.gov/documents/2026/07/22/2026-12345/notice"
    assert row["published_at"] == "2026-07-22"
    assert row["source"] == "federal_register"


@responses.activate
def test_fetch_all_configured_returns_empty_on_http_error():
    responses.add(responses.GET, federal_register.FEDERAL_REGISTER_BASE, status=404)

    df = federal_register.fetch_all_configured()
    assert df.empty
