"""Live FX rates: parsed and sanity-checked, cached, and never fatal."""
import httpx
import pytest

from scout.analysis.salary import RATES_TO_USD, convert
from scout.tools import fx


@pytest.fixture
def live(monkeypatch):
    monkeypatch.delenv("SCOUT_OFFLINE", raising=False)
    monkeypatch.setattr(fx, "_cache", None)
    monkeypatch.setattr(fx, "_failed_at", 0.0)


def _respond(monkeypatch, handler):
    real = httpx.get
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(fx.httpx, "get", lambda url, **kw: httpx.Client(transport=transport).get(url, **kw))
    return real


def test_live_rates_parsed_and_junk_dropped(live, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, json={"base": "USD", "date": "2026-12-14",
                                         "rates": {"INR": 92.19, "EUR": 0.93, "XXX": 5, "GBP": -1,
                                                   "SGD": 0.0001, "CAD": True}})
    _respond(monkeypatch, handler)
    rates, date, source = fx.get_rates()
    assert date == "2026-12-14" and "live" in source
    assert rates["INR"] == pytest.approx(1 / 92.19)
    assert "XXX" not in rates and rates["GBP"] == RATES_TO_USD["GBP"]  # bad value keeps the static rate
    assert rates["SGD"] == RATES_TO_USD["SGD"] and rates["CAD"] == RATES_TO_USD["CAD"]  # wild / non-numeric
    assert convert(92.19, "INR", "USD", rates) == pytest.approx(1.0)
    fx.get_rates()
    assert len(calls) == 1  # second call served from cache


def test_failure_falls_back_to_static_and_backs_off(live, monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503)
    _respond(monkeypatch, handler)
    rates, date, source = fx.get_rates()
    assert rates is RATES_TO_USD and source == "static reference rates"
    fx.get_rates()
    assert len(calls) == 1  # no retry inside the back-off window


@pytest.mark.parametrize("body", [{"rates": [1, 2]}, ["x"], {"date": "2026-12-14"}])
def test_malformed_response_never_raises(live, monkeypatch, body):
    _respond(monkeypatch, lambda request: httpx.Response(200, json=body))
    assert fx.get_rates()[2] == "static reference rates"


def test_offline_mode_never_calls_network(monkeypatch):
    monkeypatch.setenv("SCOUT_OFFLINE", "1")
    monkeypatch.setattr(fx, "_fetch", lambda: (_ for _ in ()).throw(AssertionError("network used")))
    assert fx.get_rates()[2] == "static reference rates"
