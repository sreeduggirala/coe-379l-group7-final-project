import responses

from fable_macro.ingest import ofac_sanctions

_URL = "https://sanctionslistservice.ofac.treas.gov/api/download/sdn_new.csv"

_SAMPLE_CSV = (
    '36,"AEROCARIBBEAN AIRLINES",-0- ,"CUBA",-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- \n'
    '306,"BANCO NACIONAL DE CUBA",-0- ,"CUBA",-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,"a.k.a. \'BNC\'."\n'
)


@responses.activate
def test_fetch_sdn_additions_parses_noheader_csv_and_nulls_out_placeholder():
    responses.add(responses.GET, _URL, body=_SAMPLE_CSV, status=200)

    df = ofac_sanctions.fetch_sdn_additions()

    assert len(df) == 2
    assert set(df["list_name"]) == {"OFAC_SDN"}
    assert set(df["entity_id"]) == {"36", "306"}
    row = df[df["entity_id"] == "306"].iloc[0]
    assert row["entity_name"] == "BANCO NACIONAL DE CUBA"
    assert row["program"] == "CUBA"
    assert row["detail"] == "a.k.a. 'BNC'."
    assert row["action"] == "add"


@responses.activate
def test_fetch_sdn_additions_returns_empty_on_empty_body():
    # The common case -- no additions since the list's last update.
    responses.add(responses.GET, _URL, body="", status=200)

    df = ofac_sanctions.fetch_sdn_additions()
    assert df.empty


@responses.activate
def test_fetch_all_configured_returns_empty_on_http_error():
    responses.add(responses.GET, _URL, status=404)

    df = ofac_sanctions.fetch_all_configured()
    assert df.empty
