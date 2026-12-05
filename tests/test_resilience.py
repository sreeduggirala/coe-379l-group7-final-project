import pytest
import requests
import responses

from aipm.resilience import with_retries


@responses.activate
def test_retries_on_5xx_then_succeeds():
    responses.add(responses.GET, "https://example.test/flaky", status=503)
    responses.add(responses.GET, "https://example.test/flaky", status=503)
    responses.add(responses.GET, "https://example.test/flaky", json={"ok": True}, status=200)

    def call():
        resp = requests.get("https://example.test/flaky")
        resp.raise_for_status()
        return resp

    result = with_retries(call, attempts=3, backoff=0.001, label="test")
    assert result.json() == {"ok": True}
    assert len(responses.calls) == 3


@responses.activate
def test_gives_up_after_max_attempts():
    responses.add(responses.GET, "https://example.test/always-down", status=500)
    responses.add(responses.GET, "https://example.test/always-down", status=500)
    responses.add(responses.GET, "https://example.test/always-down", status=500)

    def call():
        resp = requests.get("https://example.test/always-down")
        resp.raise_for_status()
        return resp

    with pytest.raises(requests.HTTPError):
        with_retries(call, attempts=3, backoff=0.001, label="test")
    assert len(responses.calls) == 3


@responses.activate
def test_non_retryable_4xx_fails_immediately():
    responses.add(responses.GET, "https://example.test/not-found", status=404)

    def call():
        resp = requests.get("https://example.test/not-found")
        resp.raise_for_status()
        return resp

    with pytest.raises(requests.HTTPError):
        with_retries(call, attempts=3, backoff=0.001, label="test")
    assert len(responses.calls) == 1  # no retries wasted on a 404


@responses.activate
def test_retries_5xx_when_caller_checks_status_afterwards():
    """The pattern every ingest module uses: a bare requests.get inside the
    wrapper, raise_for_status() after it returns."""
    responses.add(responses.GET, "https://example.test/flaky", status=503)
    responses.add(responses.GET, "https://example.test/flaky", json={"ok": True}, status=200)

    resp = with_retries(lambda: requests.get("https://example.test/flaky"), attempts=3, backoff=0.001)
    resp.raise_for_status()
    assert resp.json() == {"ok": True}
    assert len(responses.calls) == 2


@responses.activate
def test_returns_last_5xx_response_when_attempts_run_out():
    for _ in range(3):
        responses.add(responses.GET, "https://example.test/down", status=502)

    resp = with_retries(lambda: requests.get("https://example.test/down"), attempts=3, backoff=0.001)
    assert resp.status_code == 502 and len(responses.calls) == 3
    with pytest.raises(requests.HTTPError):
        resp.raise_for_status()


@responses.activate
def test_returned_4xx_is_not_retried():
    responses.add(responses.GET, "https://example.test/bad", status=400)
    resp = with_retries(lambda: requests.get("https://example.test/bad"), attempts=3, backoff=0.001)
    assert resp.status_code == 400 and len(responses.calls) == 1
