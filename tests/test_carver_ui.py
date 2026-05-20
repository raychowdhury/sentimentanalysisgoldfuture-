"""Smoke test for /strategies page — confirms all 34 unit IDs render."""

import pytest

from carver import registry


@pytest.fixture
def client():
    import app as app_module
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


def test_strategies_page_renders_all_ids(client):
    r = client.get("/strategies")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    for u in registry.all_units():
        assert u.id in html, f"missing {u.id} in /strategies HTML"


def test_strategies_list_endpoint(client):
    r = client.get("/api/strategies/list")
    assert r.status_code == 200
    data = r.get_json()
    ids = {u["id"] for u in data["units"]}
    expected = {f"S{n:02d}" for n in range(1, 31)} | {f"T{n:02d}" for n in range(1, 5)}
    assert ids == expected


def test_backtest_endpoint_handles_missing_id(client):
    r = client.post("/api/strategies/backtest", json={})
    assert r.status_code == 400


def test_backtest_endpoint_deferred_status(client):
    r = client.post("/api/strategies/backtest", json={"strategy_id": "S26"})
    assert r.status_code == 200
    assert r.get_json()["status"] == "deferred"
