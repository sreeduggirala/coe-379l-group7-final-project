"""Generic retry/backoff wrapper for ingestion modules.

Every module makes a handful of calls to a different external API each
day; a single transient blip (timeout, connection reset, 429/5xx)
shouldn't fail the whole module for the day. Wrap the actual network
call: `with_retries(lambda: requests.get(...), label="fred")`.

Non-retryable errors (4xx other than 429 -- a bad request, a bad API key,
a 404) fail immediately instead of retrying, since retrying won't fix them.
"""

from __future__ import annotations

import time
from typing import Callable, TypeVar

import requests

T = TypeVar("T")

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def with_retries(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    backoff: float = 1.0,
    label: str = "",
) -> T:
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            if status is not None and status not in _RETRYABLE_STATUS:
                raise  # non-retryable -- fail immediately, don't waste attempts
            last_exc = e
        except (requests.ConnectionError, requests.Timeout) as e:
            last_exc = e

        if attempt < attempts - 1:
            delay = backoff * (2**attempt)
            prefix = f"[{label}] " if label else ""
            print(f"{prefix}retrying after {delay:.0f}s (attempt {attempt + 1}/{attempts}): {last_exc}")
            time.sleep(delay)

    raise last_exc
