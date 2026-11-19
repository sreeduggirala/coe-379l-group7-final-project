import pytest
import requests
import responses

from fable_macro.resilience import with_retries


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
