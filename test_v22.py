"""Tests for v2.2.0: free daily sample, /v1/price-history, /v1/review-summary (HTTP + MCP + discovery)."""
import base64
import json
import re
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
import price_history
import review_summary
from main import ENDPOINTS, Settings, create_app

HERE = Path(__file__).parent
ITEM = {"title": "Apple iPhone 13 128GB", "category": "smartphones", "brand": "Apple", "condition": "good", "age_months": 36,
        "original_price_usd": 799}
FREE = {"X-Free-Sample": "1"}
DEMO = {"X-Demo-Payment": "test", "X-Payer": "0xPayer000000000000000000000000000000000001"}
DEFAULT_PAY_TO = "0xAC95D2e0Fdb30aD96f95DA90c02d5bfCFb8b19f9"
MCP_H = {"Accept": "application/json, text/event-stream"}


def make_client(tmp_path, **kw):
    kw.setdefault("db_path", str(tmp_path / "t.db"))
    kw.setdefault("demo_mode", False)
    return TestClient(create_app(Settings.from_env(**kw)))


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path) as c:
        yield c


@pytest.fixture
def demo_client(tmp_path):
    with make_client(tmp_path, demo_mode=True) as c:
        yield c


def rpc(c, method, params=None, mid=1, headers=None):
    return c.post("/mcp", json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}, headers={**MCP_H, **(headers or {})})


def ep(path):
    return next(e for e in ENDPOINTS if e.path == path)


def usage_rows(tmp_path):
    con = sqlite3.connect(str(tmp_path / "t.db"))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM usage_log")]
    finally:
        con.close()


# ============================================================ version / packaging
def test_version_bumped(client):
    assert main.APP_VERSION == "2.2.0"
    assert client.get("/health").json()["version"] == "2.2.0"
    assert json.loads((HERE / "server.json").read_text())["version"] == "2.2.0"


def test_pay_to_unchanged_and_new_prices(client):
    assert main.DEFAULT_PAY_TO == DEFAULT_PAY_TO
    assert ep("/v1/price-history").price_usdc == "0.015" and ep("/v1/review-summary").price_usdc == "0.015"
    assert ep("/v1/value").price_usdc == "0.01"


def test_dockerfile_copies_every_local_module():
    docker = (HERE / "Dockerfile").read_text()
    copied = set(re.search(r"COPY (.+?) \./", docker).group(1).split())
    needed = set()
    for f in ("main.py", "mcp_server.py", "price_history.py", "review_summary.py"):
        for m in re.findall(r"^(?:import|from) (\w+)", (HERE / f).read_text(), re.M):
            if (HERE / f"{m}.py").exists():
                needed.add(f"{m}.py")
    assert needed <= copied, needed - copied
    assert not any(x.startswith("strategy_") or x == "frame.png" for x in copied)


# ============================================================ free sample (HTTP)
def test_free_sample_is_opt_in_so_probes_still_get_402(client):
    r = client.post("/v1/value", json=ITEM)
    assert r.status_code == 402
    assert r.headers["X-Free-Sample-Available"] == "true" and "X-Free-Sample: 1" in r.headers["X-Free-Sample-How"]
    assert client.get("/v1/value").status_code == 402 and client.head("/v1/value").status_code == 402  # probes never consume or run


def test_free_sample_first_call_free_second_402(client, tmp_path):
    r = client.post("/v1/value", json=ITEM, headers=FREE)
    assert r.status_code == 200, r.text
    assert r.headers["X-Free-Sample"] == "used" and r.headers["X-Free-Sample-Remaining"] == "0"
    assert r.json()["mid"] > 0 and "valuation_id" in r.json()
    r2 = client.post("/v1/value", json=ITEM, headers=FREE)
    assert r2.status_code == 402
    assert "already used" in r2.json()["error"] and "PAYMENT-REQUIRED" in r2.headers
    assert client.post("/v1/value", json=ITEM).status_code == 402  # normal 402 still applies
    s = client.get("/v1/stats").json()
    assert s["free_sample_calls_today"] == 1 and s["paid_calls"] == 0 and s["total_revenue_usdc"] == 0
    rows = [r for r in usage_rows(tmp_path) if r["status_code"] == 200 and r["endpoint"] == "/v1/value"]
    assert len(rows) == 1 and rows[0]["quoted_usdc_atomic"] == 0 and rows[0]["paid_usdc_atomic"] == 0 and rows[0]["payment_verified"] == 0


def test_free_sample_alias_and_query_param(client):
    assert client.post("/v1/valuation?free_sample=1", json=ITEM).status_code == 200
    assert client.post("/v1/value", json=ITEM, headers=FREE).status_code == 402  # same client, same day


def test_failed_request_does_not_use_up_the_sample(client):
    assert client.post("/v1/value", json={"title": ""}, headers=FREE).status_code == 422
    assert client.post("/v1/value", json={"title": "x", "condition": "shiny"}, headers=FREE).status_code == 422
    assert client.post("/v1/value", json=ITEM, headers=FREE).status_code == 200


def test_client_id_cannot_widen_the_per_ip_limit(client):
    assert client.post("/v1/value", json=ITEM, headers={**FREE, "X-Client-Id": "agent-a"}).status_code == 200
    assert client.post("/v1/value", json=ITEM, headers={**FREE, "X-Client-Id": "agent-b"}).status_code == 402


def test_free_sample_only_on_value_endpoint(client):
    for e in ENDPOINTS:
        if e.path != "/v1/value":
            assert client.request(e.method, e.path, json=e.example, headers=FREE).status_code == 402, e.path


def test_payment_header_wins_over_free_sample(tmp_path):
    with make_client(tmp_path, demo_mode=True) as c:
        r = c.post("/v1/value", json=ITEM, headers={**FREE, **DEMO})
        assert r.status_code == 200 and r.headers["X-Payment-Mode"] == "demo" and "X-Free-Sample" not in r.headers
        assert c.post("/v1/value", json=ITEM, headers=FREE).status_code == 200  # sample still unused


def test_free_sample_disabled_and_configurable(tmp_path):
    with make_client(tmp_path, free_sample_per_day=0) as c:
        r = c.post("/v1/value", json=ITEM, headers=FREE)
        assert r.status_code == 402 and "X-Free-Sample-Available" not in r.headers
    with make_client(tmp_path / "two", free_sample_per_day=2) if (tmp_path / "two").mkdir() is None else None as c:
        assert [c.post("/v1/value", json=ITEM, headers=FREE).status_code for _ in range(3)] == [200, 200, 402]


def test_global_daily_cap(tmp_path):
    with make_client(tmp_path, free_sample_daily_cap=1) as c:
        assert c.post("/v1/value", json=ITEM, headers={**FREE, "X-Forwarded-For": "1.1.1.1"}).status_code == 200
        con = sqlite3.connect(str(tmp_path / "t.db"))
        con.execute("UPDATE free_calls SET client_key = 'ip:other' WHERE client_key LIKE 'ip:%'")  # a different client; global row remains
        con.commit(); con.close()
        r = c.post("/v1/value", json=ITEM, headers=FREE)
        assert r.status_code == 402 and "service-wide" in r.json()["error"]


def test_claim_resets_next_day_and_is_hashed(tmp_path):
    db = str(tmp_path / "x.db")
    main.init_db(db)
    keys = ["ip:abc"]
    assert main.claim_free_sample(db, keys, 1, 0, day="2026-12-14")[0] is True
    assert main.claim_free_sample(db, keys, 1, 0, day="2026-12-14")[0] is False
    assert main.claim_free_sample(db, keys, 1, 0, day="2026-12-15")[0] is True
    main.release_free_sample(db, keys, "2026-12-15")
    assert main.claim_free_sample(db, keys, 1, 0, day="2026-12-15")[0] is True
    old = main.claim_free_sample(db, ["ip:zzz"], 1, 0, day="2026-12-30")  # purges rows older than 7 days
    assert old[0] and sqlite3.connect(db).execute("SELECT COUNT(*) FROM free_calls WHERE day = '2026-12-14'").fetchone()[0] == 0


def test_database_stores_no_raw_ip_or_client_id(client, tmp_path):
    client.post("/v1/value", json=ITEM, headers={**FREE, "X-Client-Id": "my-secret-agent-name"})
    con = sqlite3.connect(str(tmp_path / "t.db"))
    keys = [r[0] for r in con.execute("SELECT client_key FROM free_calls")]
    assert "*" in keys and any(k.startswith("ip:") for k in keys) and any(k.startswith("cid:") for k in keys)
    assert not any("testclient" in k or "my-secret-agent-name" in k for k in keys)


def test_free_sample_documented_in_discovery(client):
    p = client.get("/pricing").json()
    assert p["free_sample"]["available"] and p["free_sample"]["per_client_per_day"] == 1
    assert "Free sample" in client.get("/pricing", headers={"Accept": "text/html"}).text
    assert "FREE SAMPLE" in client.get("/llms.txt").text and "X-Free-Sample: 1" in client.get("/llms.txt").text
    assert client.get("/.well-known/x402.json").json()["free_sample"]["available"]
    assert client.get("/.well-known/agent.json").json()["free_sample"]["available"]
    m = client.get("/.well-known/mcp.json").json()
    assert m["free_sample"]["mcp_tool"] == "value_product"
    assert any(t["name"] == "value_product" and "free_sample" in t for t in m["tools"])
    assert "free_sample" in (HERE / "README.md").read_text().lower() or "free sample" in (HERE / "README.md").read_text().lower()
    assert "X-Free-Sample" in client.get("/openapi.json").json()["info"]["x-guidance"]


# ============================================================ free sample (MCP)
def test_mcp_free_sample_flow(client):
    args = {**ITEM, "free_sample": True}
    r = rpc(client, "tools/call", {"name": "value_product", "arguments": args}).json()["result"]
    assert "isError" not in r and r["structuredContent"]["mid"] > 0
    assert r["_meta"]["x402/free-sample"]["used"] is True and r["_meta"]["x402/free-sample"]["remaining_today"] == 0
    r2 = rpc(client, "tools/call", {"name": "value_product", "arguments": args}).json()["result"]
    assert r2["isError"] is True and r2["structuredContent"]["x402Version"] == 2 and "already used" in r2["structuredContent"]["error"]
    # HTTP sample shares the same per-client budget
    assert client.post("/v1/value", json=ITEM, headers=FREE).status_code == 402


def test_mcp_without_flag_and_invalid_args_do_not_consume(client):
    r = rpc(client, "tools/call", {"name": "value_product", "arguments": ITEM}).json()["result"]
    assert r["isError"] is True and r["structuredContent"]["x402Version"] == 2
    bad = rpc(client, "tools/call", {"name": "value_product", "arguments": {"title": "", "free_sample": True}}).json()["result"]
    assert bad["isError"] is True and "invalid arguments" in bad["structuredContent"]["error"]
    ok = rpc(client, "tools/call", {"name": "value_product", "arguments": {**ITEM, "free_sample": True}}).json()["result"]
    assert "isError" not in ok


def test_mcp_tool_and_about_pricing_mention_free_sample(client):
    tools = {t["name"]: t for t in rpc(client, "tools/list").json()["result"]["tools"]}
    assert "FREE SAMPLE" in tools["value_product"]["description"] and "free_sample" in tools["value_product"]["inputSchema"]["properties"]
    assert "FREE SAMPLE" not in tools["verify_listing"]["description"]
    about = rpc(client, "tools/call", {"name": "about", "arguments": {}}).json()["result"]["structuredContent"]
    pr = rpc(client, "tools/call", {"name": "pricing", "arguments": {}}).json()["result"]["structuredContent"]
    assert about["free_sample"]["available"] and pr["free_sample"]["per_client_per_day"] == 1
    assert {"price_history", "review_summary"} <= {t["tool"] for t in pr["tools"]}
    assert "free_sample" in rpc(client, "initialize", {}).json()["result"]["instructions"]


# ============================================================ price history
def test_price_history_http_demo(demo_client):
    r = demo_client.post("/v1/price-history", json=ep("/v1/price-history").example, headers=DEMO)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["estimate"] is True and j["data_source"] == "heuristic_model" and "ESTIMATE" in j["label"] and "no real sales history" in j["disclaimer"].lower()
    assert len(j["history"]) == 13 and len(j["forecast"]) == 3
    rng = j["estimated_price_range"]
    assert 0 < rng["low"] < rng["mid"] < rng["high"]
    assert j["history"][-1]["mid"] == rng["mid"] and j["history"][-1]["months_ago"] == 0
    mids = [p["mid"] for p in j["history"]] + [p["mid"] for p in j["forecast"]]
    assert mids == sorted(mids, reverse=True)  # smartphones depreciate
    assert j["trend"]["direction"] == "falling" and j["trend"]["avg_monthly_change_pct"] < 0 and 0 < j["confidence"] < 1


def test_price_history_is_deterministic_and_matches_valuation():
    d = {"product": "Apple iPhone 13 128GB", "condition": "good", "age_months": 36, "original_price_usd": 799, "history_months": 6, "forecast_months": 2}
    a = price_history.estimate(d, today=date(2026, 12, 14))
    b = price_history.estimate(dict(d), today=date(2026, 12, 14))
    assert a == b and a["history"][0]["month"] == "2026-06" and a["history"][-1]["month"] == "2026-12" and a["forecast"][-1]["month"] == "2027-02"
    from valuation import value_item
    v = value_item({"title": "Apple iPhone 13 128GB", "category": "smartphones", "brand": "apple", "condition": "good", "age_months": 36, "original_price_usd": 799})
    assert a["estimated_price_range"]["mid"] == v["mid"]  # same engine as /v1/value
    assert a["product"]["category"] == "smartphones" and a["product"]["category_source"] == "keywords" and a["product"]["brand"] == "apple"


def test_price_history_url_input_not_fetched():
    j = price_history.estimate({"product": "https://www.example-shop.com/p/Sony-WH-1000XM4-Wireless-Headphones/dp/B0863TXGM3?ref=x", "age_months": 30}, today=date(2026, 12, 1))
    assert j["product"]["input_type"] == "url" and j["product"]["url_host"] == "www.example-shop.com"
    assert j["product"]["name"] == "Sony WH 1000XM4 Wireless Headphones" and j["product"]["category"] == "audio"
    assert any("NOT fetched" in a for a in j["assumptions"])


def test_price_history_validation(demo_client):
    for body in ({"product": "x"}, {"product": "https://example.com/"}, {"product": "ftp://x/y"} if False else {"product": "https://example.com/12345678"},
                 {"product": "iPhone 13", "condition": "shiny"}, {"product": "iPhone 13", "history_months": 0}, {"product": "iPhone 13", "history_months": 61},
                 {"product": "iPhone 13", "forecast_months": 13}, {}):
        assert demo_client.post("/v1/price-history", json=body, headers=DEMO).status_code == 422, body
    assert demo_client.get("/v1/stats").json()["paid_calls"] == 0  # validation failures are not charged


def test_price_history_short_age_truncates_history_and_defaults_are_disclosed():
    j = price_history.estimate({"product": "Obscure widget", "history_months": 12}, today=date(2026, 12, 14))
    assert j["product"]["age_source"] == "assumed" and any("assumed 24" in a for a in j["assumptions"]) and j["product"]["category"] == "general"
    j2 = price_history.estimate({"product": "Apple iPad Air", "age_months": 4, "history_months": 12, "forecast_months": 0}, today=date(2026, 12, 14))
    assert len(j2["history"]) == 5 and j2["forecast"] == [] and any("History starts" in a for a in j2["assumptions"])


def test_price_history_comps_anchor_and_collectibles_stable():
    comps = [{"price": 400, "sold": True, "days_ago": 5}, {"price": 410, "sold": True, "days_ago": 9}, {"price": 395, "sold": True, "days_ago": 20}]
    base = price_history.estimate({"product": "Apple iPhone 13", "age_months": 36, "original_price_usd": 799}, today=date(2026, 12, 14))
    anch = price_history.estimate({"product": "Apple iPhone 13", "age_months": 36, "original_price_usd": 799, "comps": comps}, today=date(2026, 12, 14))
    assert anch["estimated_price_range"]["mid"] != base["estimated_price_range"]["mid"] and any("comps" in a for a in anch["assumptions"])
    col = price_history.estimate({"product": "Vintage figurine", "category": "collectibles", "age_months": 120}, today=date(2026, 12, 14))
    assert col["trend"]["direction"] == "stable"


# ============================================================ review summary
REVIEWS = [
    {"text": "Great sound and the battery lasts all week. Very comfortable too.", "rating": 5},
    {"text": "Excellent build quality, sturdy and well-made. Easy setup.", "rating": 5},
    {"text": "Sound is amazing but the price is too high.", "rating": 4},
    {"text": "Stopped charging after three months. Support was slow and unhelpful.", "rating": 1},
    "The battery is terrible and it died quickly. Not good at all.",
    "It is fine, nothing special.",
]


def test_review_summary_http(demo_client):
    r = demo_client.post("/v1/review-summary", json={"product": "Sony WH-1000XM4", "reviews": REVIEWS}, headers=DEMO)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["estimate"] is True and "no LLM" in j["method"] and j["reviews_analyzed"] == 6
    assert j["sentiment"]["overall"] in ("positive", "mixed") and j["sentiment"]["positive"] >= 3 and j["sentiment"]["negative"] >= 1
    assert j["sentiment"]["average_rating"] == round((5 + 5 + 4 + 1) / 4, 2)
    pro_names = {p["aspect"] for p in j["pros"]}
    con_names = {c["aspect"] for c in j["cons"]}
    assert "sound" in pro_names and "build quality" in pro_names
    assert "customer service" in con_names or "price / value" in con_names or "reliability" in con_names
    assert all(p["example"] for p in j["pros"] + j["cons"]) and "Sony WH-1000XM4" in j["summary"] and 0 < j["confidence"] < 1


def test_review_summary_negation_and_polarity():
    pos = review_summary.summarize({"reviews": ["Love it, works perfectly and looks beautiful.", "Fantastic quality, highly recommend."]})
    neg = review_summary.summarize({"reviews": ["Terrible. Broke after a week, total waste of money.", "Awful quality, very disappointing, not worth it."]})
    notgood = review_summary.summarize({"reviews": ["This is not good.", "Not great, not happy."]})
    assert pos["sentiment"]["overall"] == "positive" and pos["sentiment"]["score"] > 0.3
    assert neg["sentiment"]["overall"] == "negative" and neg["sentiment"]["score"] < -0.3
    assert notgood["sentiment"]["overall"] == "negative"


def test_review_summary_duplicates_few_and_no_signal():
    j = review_summary.summarize({"reviews": ["Great product!", "great product!!", "Great   product"]})
    assert j["reviews_analyzed"] == 1 and j["duplicates_ignored"] == 2 and any("Very few" in n for n in j["notes"])
    j2 = review_summary.summarize({"reviews": ["Muy buen producto, llegó rápido", "Excelente calidad"]})
    assert j2["sentiment"]["overall"] == "neutral" and any("recognizable" in n for n in j2["notes"]) and j2["confidence"] < 0.3


def test_review_summary_rating_only_and_deterministic():
    d = {"reviews": [{"text": "ok", "rating": 5}, {"text": "ok", "rating": 1}, {"text": "meh ok", "rating": 5}], "max_points": 3}
    assert review_summary.summarize(d) == review_summary.summarize(json.loads(json.dumps(d)))
    assert review_summary.summarize(d)["sentiment"]["average_rating"] == 3.67


def test_review_summary_validation(demo_client):
    for body in ({"reviews": []}, {}, {"reviews": [""]}, {"reviews": [{"text": ""}]}, {"reviews": [{"text": "ok", "rating": 6}]},
                 {"reviews": ["ok"], "max_points": 0}, {"reviews": ["ok"] * 201}, {"reviews": ["x" * 5001]}, {"reviews": [5]}):
        assert demo_client.post("/v1/review-summary", json=body, headers=DEMO).status_code == 422, str(body)[:60]


# ============================================================ 402 metadata, discovery, MCP for the new endpoints
@pytest.mark.parametrize("path", ["/v1/price-history", "/v1/review-summary"])
def test_new_endpoints_402_metadata_and_discovery(client, path):
    e = ep(path)
    r = client.post(path, json=e.example)
    assert r.status_code == 402
    h = json.loads(base64.b64decode(r.headers["PAYMENT-REQUIRED"]))
    assert h["accepts"][0]["amount"] == "15000" and h["accepts"][0]["payTo"] == DEFAULT_PAY_TO and h["resource"]["url"].endswith(path)
    bz = h["extensions"]["bazaar"]
    assert bz["info"]["input"]["body"] == e.example and bz["schema"]["properties"]["input"]["properties"]["body"]["type"] == "object"
    v1 = r.json()["x402v1"]["accepts"][0]
    assert v1["maxAmountRequired"] == "15000" and set(v1["outputSchema"]["input"]["bodyFields"]) == set(e.example)
    assert v1["outputSchema"]["input"]["method"] == "POST" and v1["outputSchema"]["output"]["description"] == e.description
    assert "X-Free-Sample-Available" not in r.headers
    assert client.get(path).status_code == 402 and client.head(path).status_code == 402
    j = client.get("/.well-known/x402.json").json()
    res = next(x for x in j["resources"] if x["resource"].endswith(path))
    assert res["extensions"]["bazaar"] and res["x402v1"]["accepts"][0]["outputSchema"]
    assert any(x["path"] == path and x["price_usdc"] == "0.015" for x in client.get("/pricing").json()["endpoints"])
    assert f"POST {path} - 0.015 USDC" in client.get("/llms.txt").text
    assert any(c["url"].endswith(path) for c in client.get("/.well-known/agent.json").json()["capabilities"])
    assert path in client.get("/openapi.json").json()["paths"] and "x-payment-info" in client.get("/openapi.json").json()["paths"][path]["post"]
    assert path in client.get("/.well-known/x402").json()["resources"][0] or any(u.endswith(path) for u in client.get("/.well-known/x402").json()["resources"])


@pytest.mark.parametrize("tool,path", [("price_history", "/v1/price-history"), ("review_summary", "/v1/review-summary")])
def test_new_mcp_tools(tmp_path, tool, path):
    with make_client(tmp_path, demo_mode=True) as c:
        tools = {t["name"]: t for t in rpc(c, "tools/list").json()["result"]["tools"]}
        assert tools[tool]["_meta"]["x402/price"]["amount"] == "15000" and tools[tool]["inputSchema"]["type"] == "object"
        un = rpc(c, "tools/call", {"name": tool, "arguments": ep(path).example}).json()["result"]
        assert un["isError"] is True and un["structuredContent"]["accepts"][0]["amount"] == "15000"
        ok = rpc(c, "tools/call", {"name": tool, "arguments": ep(path).example, "_meta": {"x402/payment": {"x402Version": 2}}}).json()["result"]
        assert "isError" not in ok and ok["structuredContent"]["estimate"] is True
        assert ok["_meta"]["x402/payment-response"]["demo"] is True
        bad = rpc(c, "tools/call", {"name": tool, "arguments": {}, "_meta": {"x402/payment": {"x402Version": 2}}}).json()["result"]
        assert bad["isError"] is True and "not charged" in bad["structuredContent"]["error"]


def test_real_payment_flow_for_new_endpoint_settles_only_on_success(tmp_path):
    calls = []

    class Fac:
        async def verify(self, payload, req, version=1):
            calls.append("verify"); return {"isValid": True, "payer": "0xabc"}

        async def settle(self, payload, req, version=1):
            calls.append("settle"); return {"success": True, "transaction": "0xtx", "payer": "0xabc", "network": "eip155:8453"}

    with make_client(tmp_path) as c:
        c.app.state.facilitator = Fac()
        e = ep("/v1/price-history")
        acc = main.accept_entry_v2(c.app.state.settings, e)
        sig = base64.b64encode(json.dumps({"x402Version": 2, "accepted": acc, "payload": {"authorization": {"from": "0xabc"}}}).encode()).decode()
        bad = c.post("/v1/price-history", json={"product": "x"}, headers={"PAYMENT-SIGNATURE": sig})
        assert bad.status_code == 422 and "settle" not in calls
        ok = c.post("/v1/price-history", json=e.example, headers={"PAYMENT-SIGNATURE": sig})
        assert ok.status_code == 200 and calls[-1] == "settle" and "PAYMENT-RESPONSE" in ok.headers
        s = c.get("/v1/stats").json()
        assert s["paid_calls"] == 1 and s["total_revenue_usdc"] == 0.015
