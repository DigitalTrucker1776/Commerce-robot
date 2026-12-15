import base64
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

import main
from main import ENDPOINTS, Settings, create_app

PAYER = "0xPayer000000000000000000000000000000000001"
DEMO = {"X-Demo-Payment": "test", "X-Payer": PAYER}
ITEM = {"title": "Apple iPhone 13 128GB", "category": "smartphones", "brand": "Apple", "condition": "good", "age_months": 36,
        "original_price_usd": 799, "has_original_box": True, "has_accessories": True}
DEFAULT_PAY_TO = "0xAC95D2e0Fdb30aD96f95DA90c02d5bfCFb8b19f9"


def make_client(tmp_path, **kw):
    kw.setdefault("db_path", str(tmp_path / "t.db"))
    kw.setdefault("demo_mode", True)
    return TestClient(create_app(Settings.from_env(**kw)))


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path) as c:
        yield c


def body_for(ep, client):
    if ep.path == "/v1/marketplace/orders":
        o = client.post("/v1/marketplace/offers", json=ep_example("/v1/marketplace/offers"), headers=DEMO).json()
        return {"offer_id": o["offer_id"], "buyer_id": "buyer-1", "quantity": 1}
    return ep.example


def ep_example(path):
    return next(e.example for e in ENDPOINTS if e.path == path)


# ------------------------------------------------------------- free/discovery
def test_health_and_index(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["database"] == "ok"
    assert client.get("/").json()["llms_txt"] == "/llms.txt"


def test_pricing_json_and_html(client):
    j = client.get("/pricing").json()
    assert {e["path"] for e in j["endpoints"]} == {e.path for e in ENDPOINTS}
    assert all(0.005 <= float(e["price_usdc"]) <= 0.05 for e in j["endpoints"])
    h = client.get("/pricing", headers={"Accept": "text/html"})
    assert h.headers["content-type"].startswith("text/html") and "/v1/bulk-quote" in h.text


def test_llms_txt_lists_every_endpoint_with_price(client):
    t = client.get("/llms.txt").text
    for e in ENDPOINTS:
        assert f"{e.method} {e.path} - {e.price_usdc} USDC" in t
    assert DEFAULT_PAY_TO in t and "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913" in t and "curl -X POST" in t


def test_well_known_x402(client):
    j = client.get("/.well-known/x402.json").json()
    assert j["x402Version"] == 2 and j["payTo"] == DEFAULT_PAY_TO and len(j["resources"]) == len(ENDPOINTS)
    assert j["network"] == "eip155:8453" and j["networkV1"] == "base"
    a = j["resources"][0]["accepts"][0]
    assert a["scheme"] == "exact" and a["network"] == "eip155:8453" and a["amount"] == str(ENDPOINTS[0].price_micro)
    assert "maxAmountRequired" not in a and j["resources"][0]["extensions"]["bazaar"]["info"]["input"]["method"] == "POST"
    a1 = j["resources"][0]["x402v1"]["accepts"][0]
    assert a1["network"] == "base" and a1["maxAmountRequired"] == str(ENDPOINTS[0].price_micro)


def test_well_known_agent(client):
    j = client.get("/.well-known/agent.json").json()
    assert j["payment"][0]["payTo"] == DEFAULT_PAY_TO and len(j["capabilities"]) == len(ENDPOINTS)


def test_nevermined_metadata_in_agent_json(tmp_path):
    with make_client(tmp_path, nevermined_api_key="nvm-secret-xyz", nevermined_plan_id="plan-1") as c:
        j = c.get("/.well-known/agent.json").json()
    assert any(p["protocol"] == "nevermined" and p["plan_id"] == "plan-1" for p in j["payment"])
    assert "nvm-secret-xyz" not in json.dumps(j)


# ------------------------------------------------------------------- 402 gate
@pytest.mark.parametrize("ep", ENDPOINTS, ids=lambda e: e.path)
def test_402_challenge_for_every_paid_endpoint(client, ep):
    r = client.request(ep.method, ep.path, json=ep.example)
    assert r.status_code == 402
    b = r.json()
    assert b["x402Version"] == 2
    a = b["accepts"][0]
    assert a["scheme"] == "exact" and a["network"] == "eip155:8453" and a["amount"] == str(ep.price_micro)
    assert a["payTo"] == DEFAULT_PAY_TO and a["asset"] == "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
    assert b["resource"]["url"].endswith(ep.path) and b["resource"]["description"]
    a1 = b["x402v1"]["accepts"][0]
    assert a1["network"] == "base" and a1["maxAmountRequired"] == str(ep.price_micro) and a1["resource"].endswith(ep.path)
    assert r.headers["X-Price-USDC"] == ep.price_usdc and r.headers["X-Payment-Network"] == "base"
    assert r.headers["X-Pay-To"] == DEFAULT_PAY_TO and "payment-info" in r.headers["Link"]


@pytest.mark.parametrize("ep", ENDPOINTS, ids=lambda e: e.path)
def test_demo_paid_flow_for_every_paid_endpoint(client, ep):
    r = client.request(ep.method, ep.path, json=body_for(ep, client), headers=DEMO)
    assert r.status_code in (200, 201), r.text
    assert r.headers["X-Payment-Mode"] == "demo" and r.headers["X-Price-USDC"] == ep.price_usdc


def test_aliases_are_gated_and_work(client):
    assert client.post("/v1/valuation", json=ITEM).status_code == 402
    assert client.post("/v1/valuation", json=ITEM, headers=DEMO).status_code == 200


def test_invalid_payload_after_payment_is_not_charged(client):
    r = client.post("/v1/value", json={"title": "", "condition": "good"}, headers=DEMO)
    assert r.status_code == 422
    s = client.get("/v1/stats").json()
    assert s["paid_calls"] == 0 and s["total_revenue_usdc"] == 0
    assert client.post("/v1/value", json={"title": "x", "condition": "shiny"}, headers=DEMO).status_code == 422


def test_free_endpoints_are_ungated(client):
    for p in ("/", "/health", "/pricing", "/llms.txt", "/.well-known/x402.json", "/.well-known/agent.json", "/v1/marketplace/offers"):
        assert client.get(p).status_code == 200, p


def test_oversized_body_rejected(client):
    r = client.post("/v1/value", content=b"x" * 300_000, headers={**DEMO, "Content-Type": "application/json"})
    assert r.status_code == 413


# ------------------------------------------------------------ valuation engine
def test_valuation_structure_and_ordering(client):
    v = client.post("/v1/value", json=ITEM, headers=DEMO).json()
    assert v["low"] < v["mid"] < v["high"]
    assert v["quick_sale_price"] < v["mid"] < v["optimal_list_price"]
    assert 0 <= v["confidence"] <= 1
    names = [f["factor"] for f in v["factors"]]
    assert names[:2] == ["base_price", "age_depreciation"]
    for n in ("brand_tier", "condition", "completeness", "market_demand"):
        assert n in names
    assert v["valuation_id"].startswith("val_")


def test_valuation_monotonic_in_condition_and_age(client):
    def mid(**kw):
        return client.post("/v1/value", json={**ITEM, **kw}, headers=DEMO).json()["mid"]
    assert mid(condition="new") > mid(condition="good") > mid(condition="poor")
    assert mid(age_months=6) > mid(age_months=48)
    assert mid(has_original_box=True) > mid(has_original_box=False)
    assert mid(is_working=False) < mid(is_working=True)
    assert mid(brand="Louis Vuitton", original_price_usd=None) > mid(brand="Unbranded", original_price_usd=None)


def test_comps_shift_value_and_raise_confidence(client):
    base = client.post("/v1/value", json=ITEM, headers=DEMO).json()
    comps = [{"price": 200, "sold": True, "days_ago": 5}] * 5
    v = client.post("/v1/value", json={**ITEM, "comps": comps}, headers=DEMO).json()
    assert v["mid"] < base["mid"] and v["confidence"] > base["confidence"]
    assert v["comps"]["blend_weight"] > 0 and "comparable_listings" in [f["factor"] for f in v["factors"]]


def test_comps_outlier_discarded(client):
    comps = [{"price": p} for p in (200, 205, 210, 195, 5000)]
    v = client.post("/v1/value", json={**ITEM, "comps": comps}, headers=DEMO).json()
    assert len(v["comps"]["discarded"]) == 1 and v["comps"]["discarded"][0]["input_price"] == 5000


def test_unknown_category_lowers_confidence(client):
    a = client.post("/v1/value", json={"title": "thing", "category": "smartphones", "condition": "good"}, headers=DEMO).json()
    b = client.post("/v1/value", json={"title": "thing", "category": "zzz-unknown", "condition": "good"}, headers=DEMO).json()
    assert b["category"] == "general" and b["confidence"] < a["confidence"] and any("not recognized" in x for x in b["assumptions"])


# ---------------------------------------------------------------- other endpoints
def test_generate_listing_and_fetch(client):
    r = client.post("/v1/generate-listing", json={**ITEM, "platform": "ebay", "features": ["Battery health 88%"]}, headers=DEMO).json()
    assert len(r["title"]) <= 80 and "Apple" in r["title"] and "- Condition:" in r["description"] and r["tags"]
    assert r["suggested_price_usd"] > 0 and 0 <= r["listing_score"] <= 100
    g = client.get("/v1/listings/" + r["listing_id"])
    assert g.status_code == 200 and g.json()["title"] == r["title"]
    assert client.get("/v1/listings/nope").status_code == 404


def test_quote_persist_and_fetch(client):
    q = client.post("/v1/quote", json={**ITEM, "ttl_hours": 2}, headers=DEMO).json()
    assert 0 < q["instant_offer_usd"] < q["estimated_value"]["mid"] and q["status"] == "open"
    assert client.get("/v1/quotes/" + q["quote_id"]).json()["instant_offer_usd"] == q["instant_offer_usd"]


def test_competitor_price_check(client):
    req = {"product": {"title": "Sony WH-1000XM4", "category": "audio", "condition": "good"}, "platform": "ebay",
           "competitor_offers": [{"price": 150}, 165, 172.5, {"price": 140, "shipping_usd": 5}], "my_price_usd": 160,
           "cost_usd": 95, "shipping_cost_usd": 8}
    r = client.post("/v1/competitor-price-check", json=req, headers=DEMO).json()
    m = r["market"]
    assert m["count"] == 4 and m["min"] == 145.0 and m["max"] == 172.5 and m["min"] <= m["median"] <= m["max"]
    pos = r["my_position"]
    assert 0 <= pos["market_percentile"] <= 100 and pos["positioning"] in ("undercut", "parity", "premium", "deep_undercut", "significant_premium")
    exp_fee = round(160 * 0.1325 + 0.30, 2)
    assert pos["net"]["marketplace_fees"] == exp_fee and pos["net"]["net_profit"] == round(160 - exp_fee - 8 - 95, 2)
    rec = r["recommendation"]
    assert rec["recommended_item_price"] >= rec["break_even_floor"] and rec["rationale"] and len(r["scenarios"]) == 3


def test_competitor_floor_binds_when_cost_high(client):
    req = {"product": {"title": "x"}, "competitor_offers": [50, 55, 60], "cost_usd": 70, "platform": "ebay", "min_margin_pct": 10}
    r = client.post("/v1/competitor-price-check", json=req, headers=DEMO).json()
    rec = r["recommendation"]
    assert rec["recommended_item_price"] == pytest.approx(rec["break_even_floor"], abs=0.01) and rec["notes"]
    assert rec["net"]["margin_pct"] >= 9.9


def test_competitor_needs_data_and_uses_marketplace_comps(client):
    base = {"product": {"title": "Kindle", "category": "electronics"}}
    assert client.post("/v1/competitor-price-check", json=base, headers=DEMO).status_code == 422
    for p in (40, 50, 60):
        client.post("/v1/marketplace/offers", json={"seller_id": "s", "title": "Kindle", "category": "electronics", "price_usd": p}, headers=DEMO)
    r = client.post("/v1/competitor-price-check", json={**base, "use_marketplace_comps": True}, headers=DEMO).json()
    assert r["data_source"] == "marketplace" and r["market"]["median"] == 50.0


def test_optimize_listing(client):
    req = {"title": "sony headphones wow!!", "description": "Great headphones, work well.", "category": "audio", "brand": "Sony",
           "condition": "good", "price_usd": 120, "platform": "ebay"}
    r = client.post("/v1/optimize-listing", json=req, headers=DEMO).json()
    assert 0 <= r["score"] <= 100 and r["issues"] and r["projected_score"] > r["score"]
    assert "wow" not in r["optimized_title"].lower() and "Sony" in r["optimized_title"] and len(r["optimized_title"]) <= 80
    assert r["optimized_description"].count("\n- ") >= 2 and r["keywords"] and r["pricing_recommendations"] and r["trust_recommendations"]


def test_optimize_good_listing_scores_higher(client):
    good = {"title": "Sony WH-1000XM4 Wireless Noise Cancelling Headphones Black - Excellent Condition", "category": "audio", "brand": "Sony",
            "condition": "excellent", "platform": "ebay", "price_usd": 150,
            "description": "- Condition: excellent, tested and fully working\n- Model WH-1000XM4, color black, 30 hours battery, 254 g\n- Includes case and cable\n"
                           "- Ships within 1 business day with tracking; returns accepted within 30 days; smoke-free home\nTested before listing, genuine Sony product, as described in photos. "
                           "Battery lasts all day, noise cancelling works perfectly, material is leatherette, size adjustable, pads are clean with no tears, no scratches on the headband."}
    bad = {"title": "HEADPHONES!!! WOW WOW", "category": "audio", "condition": "good", "platform": "ebay", "price_usd": 900, "description": "nice"}
    g = client.post("/v1/optimize-listing", json=good, headers=DEMO).json()["score"]
    b = client.post("/v1/optimize-listing", json=bad, headers=DEMO).json()["score"]
    assert g > b + 30


def test_bulk_quote_and_limits(client):
    items = [{**ITEM, "quantity": 3}, {"title": "Nike Air Max 90", "category": "shoes", "brand": "Nike", "condition": "good", "quantity": 1}]
    r = client.post("/v1/bulk-quote", json={"items": items}, headers=DEMO).json()
    t = r["totals"]
    assert r["item_count"] == 2 and r["unit_count"] == 4 and len(r["items"]) == 2
    assert t["quick_liquidation_payout"] < t["quick_sale_value"] < t["estimated_resale_value"] or t["quick_liquidation_payout"] < t["estimated_resale_value"]
    assert r["items"][0]["saturation_factor"] < 1 and r["items"][1]["saturation_factor"] == 1
    assert client.get("/v1/bulk-quotes/" + r["bulk_quote_id"]).json()["totals"] == t
    fifty = {"items": [{"title": f"Item {i}", "category": "books", "condition": "good"} for i in range(50)]}
    big = client.post("/v1/bulk-quote", json=fifty, headers=DEMO).json()
    assert big["volume_tier"]["payout_rate"] == 0.90
    assert client.post("/v1/bulk-quote", json={"items": fifty["items"] + [fifty["items"][0]]}, headers=DEMO).status_code == 422
    assert client.post("/v1/bulk-quote", json={"items": []}, headers=DEMO).status_code == 422


def test_marketplace_flow(client):
    o = client.post("/v1/marketplace/offers", json={"seller_id": "s1", "title": "Used Kindle", "category": "electronics", "condition": "used", "price_usd": 55, "quantity": 2}, headers=DEMO)
    assert o.status_code == 201
    oid = o.json()["offer_id"]
    lst = client.get("/v1/marketplace/offers", params={"category": "electronics", "q": "kindle", "max_price_usd": 60}).json()
    assert lst["count"] == 1 and lst["offers"][0]["price_usd"] == 55
    assert client.post("/v1/marketplace/orders", json={"offer_id": oid, "buyer_id": "s1"}, headers=DEMO).status_code == 422
    ord1 = client.post("/v1/marketplace/orders", json={"offer_id": oid, "buyer_id": "b1", "quantity": 2}, headers=DEMO)
    assert ord1.status_code == 201 and ord1.json()["total_usd"] == 110
    assert client.post("/v1/marketplace/orders", json={"offer_id": oid, "buyer_id": "b2"}, headers=DEMO).status_code == 409
    assert client.get("/v1/marketplace/offers").json()["count"] == 0
    assert client.get("/v1/marketplace/orders/" + ord1.json()["order_id"]).json()["total_usd"] == 110
    assert client.post("/v1/marketplace/orders", json={"offer_id": "missing", "buyer_id": "b"}, headers=DEMO).status_code == 404


def test_marketplace_sql_injection_is_inert(client):
    client.post("/v1/marketplace/offers", json={"seller_id": "s", "title": "Thing", "price_usd": 5}, headers=DEMO)
    r = client.get("/v1/marketplace/offers", params={"q": "'; DROP TABLE offers; --"})
    assert r.status_code == 200 and r.json()["count"] == 0
    assert client.get("/v1/marketplace/offers").json()["count"] == 1


# --------------------------------------------------------- stats & persistence
def test_stats_tracking(client):
    client.post("/v1/value", json=ITEM)  # 402
    client.post("/v1/value", json=ITEM)  # 402
    client.post("/v1/value", json=ITEM, headers=DEMO)
    client.post("/v1/quote", json=ITEM, headers={**DEMO, "X-Payer": "other"})
    client.post("/v1/quote", json=ITEM, headers=DEMO)
    client.get("/nope")
    s = client.get("/v1/stats").json()
    assert s["challenges_402"] == 2 and s["paid_calls"] == 3
    assert s["conversion_rate"] == pytest.approx(3 / 5, abs=1e-4)
    assert s["total_revenue_usdc"] == pytest.approx(0.03) and s["demo_revenue_usdc"] == pytest.approx(0.03) and s["real_revenue_usdc"] == 0
    by = {e["endpoint"]: e for e in s["revenue_by_endpoint"]}
    assert by["/v1/value"]["revenue_usdc"] == pytest.approx(0.01) and by["/v1/value"]["challenges_402"] == 2
    assert by["/v1/quote"]["paid_calls"] == 2 and "(unmatched)" in by
    assert s["unique_paying_payers"] == 2 and s["calls_per_payer"] == pytest.approx(1.5)


def test_usage_log_columns(client, tmp_path):
    client.post("/v1/value", json=ITEM, headers=DEMO)
    con = sqlite3.connect(str(tmp_path / "t.db"))
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM usage_log WHERE endpoint='/v1/value'").fetchone()
    for col in ("created_at", "endpoint", "method", "status_code", "payer", "quoted_usdc_atomic", "paid_usdc_atomic", "payment_verified", "latency_ms"):
        assert col in row.keys()
    assert row["payer"] == PAYER and row["quoted_usdc_atomic"] == 10000 and row["payment_verified"] == 1 and row["latency_ms"] >= 0
    con.close()


def test_stats_admin_gate(tmp_path):
    with make_client(tmp_path, admin_api_key="s3cret") as c:
        assert c.get("/v1/stats").status_code == 401
        assert c.get("/v1/stats", headers={"X-Admin-Key": "wrong"}).status_code == 401
        assert c.get("/v1/stats", headers={"X-Admin-Key": "s3cret"}).status_code == 200


def test_persistence_across_app_reload(tmp_path):
    db = str(tmp_path / "persist.db")
    with make_client(tmp_path, db_path=db) as c1:
        oid = c1.post("/v1/marketplace/offers", json={"seller_id": "s", "title": "Lamp", "price_usd": 12}, headers=DEMO).json()["offer_id"]
        qid = c1.post("/v1/quote", json=ITEM, headers=DEMO).json()["quote_id"]
        bid = c1.post("/v1/bulk-quote", json={"items": [ITEM]}, headers=DEMO).json()["bulk_quote_id"]
        lid = c1.post("/v1/generate-listing", json=ITEM, headers=DEMO).json()["listing_id"]
        c1.post("/v1/value", json=ITEM, headers=DEMO)
    with make_client(tmp_path, db_path=db) as c2:  # brand-new app + connections on same file
        assert c2.get("/v1/marketplace/offers").json()["count"] == 1
        for url in (f"/v1/quotes/{qid}", f"/v1/bulk-quotes/{bid}", f"/v1/listings/{lid}"):
            assert c2.get(url).status_code == 200, url
        assert c2.get("/v1/stats").json()["paid_calls"] == 5
        assert c2.post("/v1/marketplace/orders", json={"offer_id": oid, "buyer_id": "b"}, headers=DEMO).status_code == 201
    con = sqlite3.connect(db)
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("listings", "quotes", "bulk_quotes", "valuations", "offers", "orders", "usage_log")}
    con.close()
    assert counts["offers"] == 1 and counts["orders"] == 1 and counts["quotes"] == 1 and counts["bulk_quotes"] == 1 and counts["listings"] == 1
    assert counts["valuations"] >= 4 and counts["usage_log"] >= 6


def test_db_path_env_var(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "sub" / "env.db"))
    monkeypatch.delenv("PAY_TO_ADDRESS", raising=False)
    with TestClient(create_app()) as c:
        c.post("/v1/value", json=ITEM, headers=DEMO)
    assert (tmp_path / "sub" / "env.db").exists()
    assert Settings.from_env().pay_to == DEFAULT_PAY_TO and Settings.from_env().network == "base"


# ------------------------------------------------------------ real (non-demo) mode
class FakeFacilitator:
    def __init__(self, valid=True, settle_ok=True):
        self.valid, self.settle_ok, self.calls, self.versions, self.reqs = valid, settle_ok, [], [], []

    async def verify(self, payload, req, version=1):
        self.calls.append(("verify", req.get("maxAmountRequired") or req.get("amount")))
        self.versions.append(version)
        self.reqs.append(req)
        return {"isValid": self.valid, "invalidReason": None if self.valid else "insufficient_funds", "payer": "0xRealPayer"}

    async def settle(self, payload, req, version=1):
        self.calls.append(("settle", req.get("maxAmountRequired") or req.get("amount")))
        self.versions.append(version)
        return {"success": self.settle_ok, "transaction": "0xabc123", "network": "base", "payer": "0xRealPayer",
                "errorReason": None if self.settle_ok else "settle_failed"}


def xpay():
    return base64.b64encode(json.dumps({"x402Version": 1, "scheme": "exact", "network": "base",
                                        "payload": {"authorization": {"from": "0xRealPayer"}, "signature": "0x"}}).encode()).decode()


def real_client(tmp_path, fac):
    c = make_client(tmp_path, demo_mode=False)
    c.app.state.facilitator = fac
    return c


def test_real_mode_rejects_demo_header_and_requires_payment(tmp_path):
    with real_client(tmp_path, FakeFacilitator()) as c:
        r = c.post("/v1/value", json=ITEM, headers=DEMO)
        assert r.status_code == 402 and r.json()["error"] == "PAYMENT-SIGNATURE header is required" and "demo_mode" not in r.json()
        assert c.post("/v1/value", json=ITEM, headers={"X-PAYMENT": "!!notbase64"}).status_code == 402


def test_real_mode_verify_and_settle(tmp_path):
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:
        r = c.post("/v1/value", json=ITEM, headers={"X-PAYMENT": xpay()})
        assert r.status_code == 200
        pr = json.loads(base64.b64decode(r.headers["X-PAYMENT-RESPONSE"]))
        assert pr["success"] and pr["transaction"] == "0xabc123"
        assert fac.calls == [("verify", "10000"), ("settle", "10000")]
        s = c.get("/v1/stats").json()
        assert s["real_revenue_usdc"] == pytest.approx(0.01) and s["demo_revenue_usdc"] == 0 and s["unique_paying_payers"] == 1


def test_real_mode_invalid_payment_and_failed_settlement_not_charged(tmp_path):
    with real_client(tmp_path, FakeFacilitator(valid=False)) as c:
        r = c.post("/v1/value", json=ITEM, headers={"X-PAYMENT": xpay()})
        assert r.status_code == 402 and r.json()["error"] == "insufficient_funds"
    with real_client(tmp_path, FakeFacilitator(settle_ok=False)) as c:
        r = c.post("/v1/value", json=ITEM, headers={"X-PAYMENT": xpay()})
        assert r.status_code == 402 and "X-PAYMENT-RESPONSE" not in r.headers
        assert c.get("/v1/stats").json()["total_revenue_usdc"] == 0


def test_real_mode_validation_error_not_settled(tmp_path):
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:
        r = c.post("/v1/value", json={"title": ""}, headers={"X-PAYMENT": xpay()})
        assert r.status_code == 422 and ("settle", "10000") not in fac.calls


def test_settings_validation(tmp_path):
    with pytest.raises(RuntimeError):
        Settings.from_env(db_path=str(tmp_path / "x.db"), pay_to="not-an-address")
    s = Settings.from_env(db_path=str(tmp_path / "x.db"), demo_mode=True)
    assert any("DEMO_MODE=true" in w for w in s.warnings)
    s2 = Settings.from_env(db_path=str(tmp_path / "x.db"), demo_mode=False)
    assert any("testnet" in w for w in s2.warnings) and any("ADMIN_API_KEY" in w for w in s2.warnings)

def test_discovery_metadata_for_indexers(client, monkeypatch):
    monkeypatch.setenv("CONTACT_EMAIL", "ops@example.com")
    r = client.post("/v1/value", json={})
    assert r.status_code == 402
    acc = r.json()["x402v1"]["accepts"][0]
    inp = acc["outputSchema"]["input"]
    assert inp["type"] == "http" and inp["method"] == "POST" and inp["discoverable"] is True
    assert r.json()["extensions"]["bazaar"]["info"]["input"]["body"]["title"]
    assert "title" in inp["bodyFields"] and acc["outputSchema"]["output"]["type"] == "json"
    spec = client.get("/openapi.json").json()
    assert spec["info"]["x-guidance"] and spec["info"]["contact"]["email"] == "ops@example.com"
    op = spec["paths"]["/v1/value"]["post"]
    assert op["x-payment-info"]["price"] == {"mode": "fixed", "currency": "USD", "amount": "0.010000"}
    assert op["x-payment-info"]["protocols"] == [{"x402": {}}] and "402" in op["responses"]
    assert spec["paths"]["/health"]["get"]["security"] == []
    assert "x-payment-info" not in spec["paths"]["/health"]["get"]
    m = client.get("/.well-known/x402.json").json()
    assert m["resources"][0]["x402v1"]["accepts"][0]["outputSchema"]["input"]["discoverable"] is True
    assert "PAYMENT-REQUIRED" in json.dumps(op["responses"]["402"])



# ------------------------------------------------------------------ x402 v2
V2_REQ = {"scheme": "exact", "network": "eip155:8453", "amount": "10000", "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
          "payTo": DEFAULT_PAY_TO, "maxTimeoutSeconds": 60, "extra": {"name": "USD Coin", "version": "2"}}


def b64d(v):
    return json.loads(base64.b64decode(v + "=" * (-len(v) % 4)))


def v2pay(**accepted_overrides):
    acc = {**V2_REQ, **accepted_overrides}
    return base64.b64encode(json.dumps({"x402Version": 2, "resource": {"url": "http://testserver/v1/value"}, "accepted": acc,
                                        "payload": {"signature": "0x", "authorization": {"from": "0xRealPayer", "to": DEFAULT_PAY_TO,
                                                                                         "value": acc["amount"]}}}).encode()).decode()


@pytest.mark.parametrize("ep", ENDPOINTS, ids=lambda e: e.path)
def test_v2_payment_required_header_for_every_paid_endpoint(tmp_path, ep):
    with make_client(tmp_path, demo_mode=False) as c:
        r = c.request(ep.method, ep.path, json=ep.example)
    assert r.status_code == 402
    h = b64d(r.headers["PAYMENT-REQUIRED"])
    assert h["x402Version"] == 2 and h["error"] == "PAYMENT-SIGNATURE header is required"
    assert h["resource"]["url"] == "http://testserver" + ep.path and h["resource"]["mimeType"] == "application/json"
    assert len(h["resource"]["serviceName"]) <= 32 and len(h["resource"]["tags"]) <= 5
    a = h["accepts"][0]
    assert a == {**V2_REQ, "amount": str(ep.price_micro)}
    bz = h["extensions"]["bazaar"]
    assert bz["info"]["input"]["type"] == "http" and bz["info"]["input"]["method"] == ep.method and bz["info"]["input"]["bodyType"] == "json"
    assert bz["schema"]["properties"]["input"]["properties"]["body"]["type"] == "object"
    body = r.json()
    assert {k: v for k, v in body.items() if k != "x402v1"} == h  # JSON body is the same v2 object
    assert "PAYMENT-REQUIRED" in r.headers.get("access-control-expose-headers", "PAYMENT-REQUIRED")


def test_v2_payment_verify_and_settle(tmp_path):
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:
        r = c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": v2pay()})
        assert r.status_code == 200, r.text
        pr = b64d(r.headers["PAYMENT-RESPONSE"])
        assert pr["success"] and pr["transaction"] == "0xabc123" and "X-PAYMENT-RESPONSE" not in r.headers
        assert fac.calls == [("verify", "10000"), ("settle", "10000")] and fac.versions == [2, 2]
        assert fac.reqs[0] == V2_REQ
        assert c.get("/v1/stats").json()["real_revenue_usdc"] == pytest.approx(0.01)


def test_v2_settle_network_defaults_to_caip2(tmp_path):
    class F(FakeFacilitator):
        async def settle(self, payload, req, version=1):
            return {"success": True, "transaction": "0xdef", "payer": "0xRealPayer"}
    with real_client(tmp_path, F()) as c:
        r = c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": v2pay()})
        assert r.status_code == 200 and b64d(r.headers["PAYMENT-RESPONSE"])["network"] == "eip155:8453"


@pytest.mark.parametrize("override", [{"payTo": "0x0000000000000000000000000000000000000001"}, {"amount": "1"},
                                      {"network": "base"}, {"network": "eip155:84532"},
                                      {"asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e"}])
def test_v2_mismatched_accepted_rejected_before_facilitator(tmp_path, override):
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:
        r = c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": v2pay(**override)})
    assert r.status_code == 402 and fac.calls == [] and b64d(r.headers["PAYMENT-REQUIRED"])["x402Version"] == 2


def test_v2_invalid_signature_and_failed_settlement_not_charged(tmp_path):
    with real_client(tmp_path, FakeFacilitator(valid=False)) as c:
        r = c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": v2pay()})
        assert r.status_code == 402 and r.json()["error"] == "insufficient_funds" and r.json()["x402Version"] == 2
    with real_client(tmp_path, FakeFacilitator(settle_ok=False)) as c:
        r = c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": v2pay()})
        assert r.status_code == 402 and b64d(r.headers["PAYMENT-RESPONSE"])["success"] is False
        assert c.get("/v1/stats").json()["total_revenue_usdc"] == 0
    with real_client(tmp_path, FakeFacilitator()) as c:
        assert c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": "!!bad"}).status_code == 402
        assert c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": base64.b64encode(b'{"x402Version":3}').decode()}).status_code == 402


def test_v1_payment_still_uses_v1_facilitator_format(tmp_path):
    fac = FakeFacilitator(valid=False)
    with real_client(tmp_path, fac) as c:
        r = c.post("/v1/value", json=ITEM, headers={"X-PAYMENT": xpay()})
    assert r.status_code == 402 and fac.versions == [1] and fac.reqs[0]["network"] == "base"
    assert fac.reqs[0]["maxAmountRequired"] == "10000" and r.json()["x402Version"] == 1  # v1 client gets v1 body
    assert b64d(r.headers["PAYMENT-REQUIRED"])["x402Version"] == 2


def test_facilitator_receives_versioned_body(tmp_path, monkeypatch):
    sent = []

    async def fake_post(self, action, payload):
        sent.append((action, payload))
        return {"isValid": False, "invalidReason": "invalid_exact_evm_signature"}
    monkeypatch.setattr(main.HttpFacilitator, "_post", fake_post)
    with make_client(tmp_path, demo_mode=False) as c:
        c.post("/v1/value", json=ITEM, headers={"PAYMENT-SIGNATURE": v2pay()})
        c.post("/v1/value", json=ITEM, headers={"X-PAYMENT": xpay()})
    assert [a for a, _ in sent] == ["verify", "verify"]
    assert sent[0][1]["x402Version"] == 2 and sent[0][1]["paymentRequirements"]["network"] == "eip155:8453"
    assert sent[0][1]["paymentPayload"]["accepted"]["amount"] == "10000"
    assert sent[1][1]["x402Version"] == 1 and sent[1][1]["paymentRequirements"]["network"] == "base"


def test_favicon_and_fanout(client):
    r = client.get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"] == "image/x-icon" and r.content[:4] == bytes([0, 0, 1, 0])
    f = client.get("/.well-known/x402").json()
    assert f["version"] == 1 and len(f["resources"]) == len(ENDPOINTS) and f["resources"][0].startswith("http")


def test_caip2_network_env_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv("X402_NETWORK", "eip155:8453")
    s = Settings.from_env(db_path=str(tmp_path / "x.db"))
    assert s.network == "base" and s.network_v2 == "eip155:8453"



# ------------------------------------------------------------ verify-listing
SCAM = next(e.example for e in ENDPOINTS if e.path == "/v1/verify-listing")


def test_verify_listing_priced_and_gated(tmp_path):
    ep = next(e for e in ENDPOINTS if e.path == "/v1/verify-listing")
    assert ep.price_micro == 15_000 and ep.price_usdc == "0.015"
    with make_client(tmp_path, demo_mode=False) as c:
        r = c.post("/v1/verify-listing", json=SCAM)
        assert r.status_code == 402
        a = b64d(r.headers["PAYMENT-REQUIRED"])["accepts"][0]
        assert a["amount"] == "15000" and a["payTo"] == DEFAULT_PAY_TO and a["network"] == "eip155:8453"


def test_verify_listing_flags_scam(client):
    r = client.post("/v1/verify-listing", json=SCAM, headers=DEMO)
    assert r.status_code == 200, r.text
    j = r.json()
    codes = {s["code"] for s in j["signals"]}
    assert j["risk_level"] in ("high", "critical") and j["risk_score"] >= 75 and j["verdict"] in ("suspicious", "likely_scam")
    assert {"price_far_below_market", "gift_card_payment", "off_platform_contact", "brand_new_seller_account"} <= codes
    assert j["price_analysis"]["price_to_market_ratio"] == pytest.approx(220 / 900, abs=1e-3)
    assert j["recommendations"] and "disclaimer" in j


def test_verify_listing_clean_listing_is_low_risk(client):
    body = {"title": "Sony WH-1000XM4 wireless headphones black", "category": "audio", "brand": "Sony", "condition": "good",
            "price_usd": 160, "market_price_usd": 170, "photo_count": 8, "seller_account_age_days": 900, "seller_feedback_count": 250,
            "seller_rating_pct": 99.6, "payment_methods": ["platform_checkout"],
            "description": "Lightly used for a year, battery holds a full day, includes case and cable. Ships next business day via tracked mail."}
    j = client.post("/v1/verify-listing", json=body, headers=DEMO).json()
    assert j["risk_level"] == "low" and j["risk_score"] < 25 and j["verdict"] == "likely_ok"


def test_verify_listing_estimates_market_and_validates(client):
    body = {"title": "Rolex Submariner replica AAA quality", "category": "watches", "brand": "Rolex", "price_usd": 150,
            "original_price_usd": 9000, "age_months": 24}
    j = client.post("/v1/verify-listing", json=body, headers=DEMO).json()
    assert j["price_analysis"]["source"].startswith("valuation_model") and j["price_analysis"]["estimated_market_usd"] > 150
    assert "counterfeit_terms" in {s["code"] for s in j["signals"]}
    assert client.post("/v1/verify-listing", json={"title": ""}, headers=DEMO).status_code == 422


# ----------------------------------------------------------------------- MCP
def rpc(c, method, params=None, mid=1):
    msg = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        msg["params"] = params
    return c.post("/mcp", json=msg, headers={"Accept": "application/json, text/event-stream"})


def test_mcp_initialize_and_list(tmp_path):
    with make_client(tmp_path, demo_mode=False) as c:
        r = rpc(c, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        assert r.status_code == 200
        res = r.json()["result"]
        assert res["protocolVersion"] == "2025-06-18" and "tools" in res["capabilities"] and res["serverInfo"]["name"]
        assert rpc(c, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"] == "2025-11-25"
        assert c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
        assert rpc(c, "ping").json()["result"] == {}
        tools = {t["name"]: t for t in rpc(c, "tools/list").json()["result"]["tools"]}
        assert {"about", "pricing", "value_product", "verify_listing", "price_history", "review_summary", "instant_quote", "generate_listing",
                "optimize_listing", "competitor_price_check", "bulk_quote", "create_marketplace_offer", "place_marketplace_order"} == set(tools)
        assert tools["verify_listing"]["inputSchema"]["type"] == "object" and "title" in tools["verify_listing"]["inputSchema"]["properties"]
        assert tools["verify_listing"]["_meta"]["x402/price"]["amount"] == "15000"
        assert rpc(c, "nope").json()["error"]["code"] == -32601
        assert c.post("/mcp", content=b"{bad", headers={"content-type": "application/json"}).json()["error"]["code"] == -32700
        assert c.get("/mcp").status_code == 405


def test_mcp_free_tools(client):
    r = rpc(client, "tools/call", {"name": "pricing", "arguments": {}}).json()["result"]
    assert not r.get("isError") and {t["tool"] for t in r["structuredContent"]["tools"]} >= {"verify_listing", "value_product"}
    a = rpc(client, "tools/call", {"name": "about", "arguments": {}}).json()["result"]["structuredContent"]
    assert a["payment"]["payTo"] == DEFAULT_PAY_TO and a["links"]["mcp"].endswith("/mcp")


@pytest.mark.parametrize("ep", ENDPOINTS, ids=lambda e: e.path)
def test_mcp_unpaid_call_returns_payment_required(tmp_path, ep):
    import mcp_server
    name = mcp_server.TOOL_MAP[ep.path][0]
    args = dict(ep.example)
    if ep.path == "/v1/marketplace/orders":
        args["offer_id"] = "off_x"
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:
        res = rpc(c, "tools/call", {"name": name, "arguments": args}).json()["result"]
        assert res["isError"] is True
        pr = res["structuredContent"]
        assert pr == json.loads(res["content"][0]["text"])
        assert pr["x402Version"] == 2 and pr["resource"]["url"] == f"mcp://tool/{name}"
        assert pr["accepts"][0] == {**V2_REQ, "amount": str(ep.price_micro)} and fac.calls == []


def mcp_payment(amount="15000", **over):
    acc = {**V2_REQ, "amount": amount, **over}
    return {"x402Version": 2, "resource": {"url": "mcp://tool/verify_listing"}, "accepted": acc,
            "payload": {"signature": "0x", "authorization": {"from": "0xRealPayer", "to": DEFAULT_PAY_TO, "value": amount}}}


def test_mcp_paid_call_verifies_runs_and_settles(tmp_path):
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:
        r = rpc(c, "tools/call", {"name": "verify_listing", "arguments": SCAM, "_meta": {"x402/payment": mcp_payment()}}).json()["result"]
        assert not r.get("isError"), r
        assert r["structuredContent"]["risk_level"] in ("high", "critical")
        assert r["_meta"]["x402/payment-response"] == {"success": True, "transaction": "0xabc123", "network": "base", "payer": "0xRealPayer"}
        assert fac.calls == [("verify", "15000"), ("settle", "15000")] and fac.versions == [2, 2]
        s = c.get("/v1/stats").json()
        assert s["real_revenue_usdc"] == pytest.approx(0.015)


def test_mcp_payment_failures_not_charged(tmp_path):
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:  # wrong amount rejected before facilitator
        r = rpc(c, "tools/call", {"name": "verify_listing", "arguments": SCAM, "_meta": {"x402/payment": mcp_payment(amount="1")}}).json()["result"]
        assert r["isError"] and "amount" in r["structuredContent"]["error"] and fac.calls == []
        # invalid args: not charged, no facilitator call
        r = rpc(c, "tools/call", {"name": "verify_listing", "arguments": {"title": ""}, "_meta": {"x402/payment": mcp_payment()}}).json()["result"]
        assert r["isError"] and "not charged" in r["structuredContent"]["error"] and fac.calls == []
        # tool error after verify (unknown offer): not settled
        p = mcp_payment(amount="10000")
        r = rpc(c, "tools/call", {"name": "place_marketplace_order", "arguments": {"offer_id": "off_missing", "buyer_id": "b"},
                                  "_meta": {"x402/payment": p}}).json()["result"]
        assert r["isError"] and r["structuredContent"]["status"] == 404 and ("settle", "10000") not in fac.calls
    with real_client(tmp_path, FakeFacilitator(valid=False)) as c:
        r = rpc(c, "tools/call", {"name": "verify_listing", "arguments": SCAM, "_meta": {"x402/payment": mcp_payment()}}).json()["result"]
        assert r["isError"] and r["structuredContent"]["error"] == "insufficient_funds"
    with real_client(tmp_path, FakeFacilitator(settle_ok=False)) as c:
        r = rpc(c, "tools/call", {"name": "verify_listing", "arguments": SCAM, "_meta": {"x402/payment": mcp_payment()}}).json()["result"]
        assert r["isError"] and r["_meta"]["x402/payment-response"]["success"] is False and "risk_score" not in r["structuredContent"]
        assert c.get("/v1/stats").json()["total_revenue_usdc"] == 0


def test_mcp_demo_mode_and_internal_bypass_is_secret(client, tmp_path):
    r = rpc(client, "tools/call", {"name": "value_product", "arguments": ITEM, "_meta": {"x402/demo": True}}).json()["result"]
    assert not r.get("isError") and r["structuredContent"]["mid"] > 0
    with make_client(tmp_path / "real", demo_mode=False) as c:  # a forged internal token does not bypass the HTTP paywall
        assert c.post("/v1/value", json=ITEM, headers={"X-Internal-MCP-Token": "guess"}).status_code == 402
        assert len(c.app.state.internal_token) == 64


def test_mcp_advertised_in_discovery(client):
    assert "/mcp" in client.get("/llms.txt").text and "x402/payment" in client.get("/llms.txt").text
    assert client.get("/.well-known/agent.json").json()["mcp"]["url"].endswith("/mcp")
    assert client.get("/.well-known/x402.json").json()["mcp"]["url"].endswith("/mcp")
    assert "/mcp" in client.get("/openapi.json").json()["paths"]




# ------------------------------------------- GET/HEAD probes on paid routes
PROBE_PATHS = sorted({p for e in ENDPOINTS for p in (e.path, *e.aliases)} - {"/v1/marketplace/offers"})


@pytest.mark.parametrize("path", PROBE_PATHS)
def test_get_and_head_on_paid_routes_return_402(tmp_path, path):
    ep = main.PROBE_ROUTE[path]
    with make_client(tmp_path, demo_mode=False) as c:
        post = c.post(ep.path, json=ep.example)
        for method in ("GET", "HEAD"):
            r = c.request(method, path)
            assert r.status_code == 402, (method, path, r.status_code)
            h = b64d(r.headers["PAYMENT-REQUIRED"])
            assert h["x402Version"] == 2 and h["accepts"] == b64d(post.headers["PAYMENT-REQUIRED"])["accepts"]
            assert h["accepts"][0]["amount"] == str(ep.price_micro) and h["accepts"][0]["payTo"] == DEFAULT_PAY_TO
            assert h["accepts"][0]["network"] == "eip155:8453" and "POST" in h["error"]
            assert r.headers["X-Pay-To"] == DEFAULT_PAY_TO and r.headers["X-Price-Atomic"] == str(ep.price_micro)
            if method == "GET":
                body = r.json()
                assert body["accepts"] == h["accepts"] and body["x402v1"]["accepts"][0]["maxAmountRequired"] == str(ep.price_micro)
                assert body["x402v1"]["accepts"][0]["network"] == "base"
            else:
                assert r.content == b""
        # a GET carrying a payment header is still just a 402 (nothing runs, nothing settles)
        r = c.get(path, headers={"PAYMENT-SIGNATURE": "abc", "X-Demo-Payment": "test"})
        assert r.status_code == 402
        assert c.get(path, headers={"X-PAYMENT": "abc"}).json()["x402Version"] == 1


def test_free_get_marketplace_offers_unchanged_and_probes_not_charged(tmp_path):
    fac = FakeFacilitator()
    with real_client(tmp_path, fac) as c:
        assert c.get("/v1/marketplace/offers").status_code == 200
        assert c.get("/v1/value", headers={"PAYMENT-SIGNATURE": v2pay()}).status_code == 402
        assert fac.calls == []
        s = c.get("/v1/stats").json()
        assert s["total_revenue_usdc"] == 0 and s["paid_calls"] == 0
        assert c.post("/v1/value", json=ITEM).status_code == 402


def test_well_known_mcp_json(client):
    r = client.get("/.well-known/mcp.json")
    assert r.status_code == 200
    j = r.json()
    assert j["url"].endswith("/mcp") and j["transport"] == "streamable-http" and j["name"]
    names = {t["name"] for t in j["tools"]}
    assert {"about", "pricing", "value_product", "verify_listing"} <= names and len(names) == 13
    assert j["authentication"]["payTo"] == DEFAULT_PAY_TO

