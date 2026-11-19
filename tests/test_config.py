import pytest

from fable_macro.config import load_sources, require_env


def test_load_sources_has_expected_top_level_keys():
    sources = load_sources()
    for key in [
        "fred", "treasury_fiscal", "bls", "eia", "cftc",
        "market_prices", "crypto", "fed_scrapes", "rss_wires", "ofr_dealer",
    ]:
        assert key in sources


def test_require_env_raises_when_missing(monkeypatch):
    monkeypatch.delenv("SOME_TEST_VAR_THAT_SHOULD_NOT_EXIST", raising=False)
    with pytest.raises(RuntimeError):
        require_env("SOME_TEST_VAR_THAT_SHOULD_NOT_EXIST")


def test_require_env_returns_value(monkeypatch):
    monkeypatch.setenv("SOME_TEST_VAR", "value123")
    assert require_env("SOME_TEST_VAR") == "value123"
