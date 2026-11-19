import io

import pandas as pd
import responses

from fable_macro.ingest import gpr

_GPR_URL = "https://www.matteoiacoviello.com/gpr_files/data_gpr_export.xls"


def _fake_gpr_xls() -> bytes:
    df = pd.DataFrame(
        {
            "month": pd.to_datetime(["2026-06-01", "2026-07-01"]),
            "GPR": [179.72, 152.67],
            "GPRT": [214.93, 175.02],
            "GPRA": [184.41, 168.84],
            "GPRHC_ZAF": [0.05, 0.01],  # a country column, should be ignored
        }
    )
    # The real file is legacy .xls, but pd.ExcelFile sniffs format from
    # content rather than a filename/extension, so an in-memory .xlsx
    # (openpyxl, no extra dependency needed) round-trips through
    # gpr.fetch_gpr_index()'s pd.ExcelFile(...).parse("Sheet1") the same way.
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Sheet1", index=False)
    return buf.getvalue()


@responses.activate
def test_fetch_gpr_index_parses_headline_columns_only():
    responses.add(responses.GET, _GPR_URL, body=_fake_gpr_xls(), status=200)

    df = gpr.fetch_gpr_index()

    assert set(df["series_id"]) == {"GPR:INDEX", "GPR:THREAT", "GPR:ACT"}
    latest = df[(df["series_id"] == "GPR:INDEX") & (df["obs_date"] == "2026-07-01")]
    assert latest.iloc[0]["value"] == 152.67


@responses.activate
def test_fetch_all_configured_returns_empty_on_http_error():
    # 404 (non-retryable) rather than 5xx -- avoids with_retries' real
    # sleep-and-retry loop, which would just slow the test down for no
    # extra coverage (that loop is resilience.py's own concern, tested there).
    responses.add(responses.GET, _GPR_URL, status=404)

    df = gpr.fetch_all_configured()
    assert df.empty
