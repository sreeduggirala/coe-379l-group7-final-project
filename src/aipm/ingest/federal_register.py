"""Federal Register document ingestion -- free, no key, real-time.

Documents (rules, notices, proposed rules) from a curated set of
macro-relevant agencies, filtered by a curated set of terms (sanctions,
tariffs, export controls, debt limit, etc.) to keep volume manageable --
federalregister.gov publishes thousands of documents/day across all
agencies. Lands in `news_headlines` (not a new table): these are
genuinely headline-shaped (title/URL/date/abstract) primary-source
government documents -- draft.py's "cite the underlying fact, embed the
real URL" rule applies to them even more cleanly than to a wire headline.
"""

from __future__ import annotations

import hashlib

import pandas as pd
import requests

from aipm.config import load_sources
from aipm.resilience import with_retries

FEDERAL_REGISTER_BASE = "https://www.federalregister.gov/api/v1/documents.json"

_FIELDS = ["title", "html_url", "publication_date", "abstract", "agencies", "document_number"]


def fetch_documents(
    agencies: list[str], terms: list[str], per_page: int = 20, published_lte: str | None = None
) -> pd.DataFrame:
    """`published_lte` ('YYYY-MM-DD') caps the publication date, newest first,
    so a historical as-of snapshot sees what was published by then."""
    # federalregister.gov full-text search uses `|` for OR and double quotes
    # for phrases; a literal "OR" is treated as a search word and matched
    # almost nothing (21 documents in total, mostly years old).
    query = " | ".join(f'"{t}"' if " " in t else t for t in terms)
    params = [("conditions[term]", query), ("per_page", per_page)]
    if published_lte:
        params += [("conditions[publication_date][lte]", published_lte), ("order", "newest")]
    params += [("conditions[agencies][]", agency) for agency in agencies]
    params += [("fields[]", field) for field in _FIELDS]

    resp = with_retries(
        lambda: requests.get(FEDERAL_REGISTER_BASE, params=params, timeout=30),
        label="federal_register",
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])

    rows = []
    for doc in results:
        agency_list = doc.get("agencies", [])
        # A document can list several agencies; prefer whichever one is
        # actually in our filter (not necessarily first) so the title
        # reflects why this document matched, not just an unrelated
        # co-listed agency (e.g. Homeland Security on a Treasury notice).
        matched = next((a["name"] for a in agency_list if a.get("slug") in agencies), None)
        short_name = matched or (agency_list[0]["name"] if agency_list else "Federal Register")
        rows.append(
            {
                "id": hashlib.sha1(f"federal_register:{doc['document_number']}".encode()).hexdigest(),
                "source": "federal_register",
                "title": f"[{short_name}] {doc['title']}",
                "link": doc["html_url"],
                "published_at": doc["publication_date"],
                "summary": doc.get("abstract"),
            }
        )
    return pd.DataFrame(rows)


def fetch_all_configured(published_lte: str | None = None, per_page: int = 20) -> pd.DataFrame:
    cfg = load_sources()["federal_register"]
    try:
        return fetch_documents(cfg["agencies"], cfg["terms"], per_page=per_page, published_lte=published_lte)
    except requests.HTTPError as e:
        print(f"[federal_register] WARNING: fetch failed: {e}")
        return pd.DataFrame()
