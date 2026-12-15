"""Remote MCP server (Streamable HTTP, JSON responses) mounted at /mcp on the same FastAPI app.

Paid tools follow the x402 MCP transport spec (coinbase/x402 specs/transports-v2/mcp.md):
  * a tools/call without payment returns a tool result with isError=true whose structuredContent is the x402 v2
    PaymentRequired object (content[0].text holds the same JSON);
  * the client retries with the PaymentPayload in params._meta["x402/payment"];
  * the server verifies with the facilitator, runs the tool, settles, and returns the settlement receipt in
    result._meta["x402/payment-response"]. Failed tools are never settled (never charged).
Free tools: about, pricing.
Free sample: value_product with arguments.free_sample=true is free once per client per UTC day (then x402 payment applies).
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any, Optional

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
LATEST_PROTOCOL = PROTOCOL_VERSIONS[0]
PAYMENT_META = "x402/payment"
PAYMENT_RESPONSE_META = "x402/payment-response"
FREE_SAMPLE_META = "x402/free-sample"
INTERNAL_HEADER = "x-internal-mcp-token"

# path -> (tool name, request model name in main, read-only?)
TOOL_MAP: dict[str, tuple[str, str, bool]] = {
    "/v1/value": ("value_product", "ValueRequest", True),
    "/v1/verify-listing": ("verify_listing", "VerifyListingRequest", True),
    "/v1/price-history": ("price_history", "PriceHistoryRequest", True),
    "/v1/review-summary": ("review_summary", "ReviewSummaryRequest", True),
    "/v1/quote": ("instant_quote", "QuoteRequest", True),
    "/v1/generate-listing": ("generate_listing", "ListingRequest", True),
    "/v1/optimize-listing": ("optimize_listing", "OptimizeRequest", True),
    "/v1/competitor-price-check": ("competitor_price_check", "CompetitorRequest", True),
    "/v1/bulk-quote": ("bulk_quote", "BulkQuoteRequest", True),
    "/v1/marketplace/offers": ("create_marketplace_offer", "OfferIn", False),
    "/v1/marketplace/orders": ("place_marketplace_order", "OrderIn", False),
}


def _rpc_result(mid: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _rpc_error(mid: Any, code: int, message: str, data: Any = None) -> dict:
    err: dict = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": mid, "error": err}


def _text_result(obj: Any, is_error: bool = False, meta: Optional[dict] = None) -> dict:
    res: dict = {"content": [{"type": "text", "text": json.dumps(obj, separators=(",", ":"))}]}
    if isinstance(obj, dict):
        res["structuredContent"] = obj
    if is_error:
        res["isError"] = True
    if meta:
        res["_meta"] = meta
    return res


def mount(app, m) -> None:
    """Register /mcp on app. m is the main module (gives access to ENDPOINTS, models and x402 helpers)."""
    st = app.state.settings
    paid = {}
    for ep in m.ENDPOINTS:
        if ep.path in TOOL_MAP:
            name, model_name, ro = TOOL_MAP[ep.path]
            paid[name] = (ep, getattr(m, model_name), ro)

    def resource_url(name: str) -> str:
        return f"mcp://tool/{name}"

    def tool_list() -> list[dict]:
        tools = [
            {"name": "about", "title": "About this server",
             "description": "Free. What this commerce toolkit does, how x402 payment works over MCP, and links to discovery files.",
             "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
             "annotations": {"readOnlyHint": True, "openWorldHint": False, "title": "About"}},
            {"name": "pricing", "title": "Tool prices",
             "description": "Free. Lists every paid tool with its USDC price per call, network, asset and payTo address.",
             "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
             "annotations": {"readOnlyHint": True, "openWorldHint": False, "title": "Pricing"}},
        ]
        for name, (ep, model, ro) in paid.items():
            schema = model.model_json_schema()
            schema.pop("title", None)
            sample = " FREE SAMPLE: set arguments.free_sample=true for 1 free call per client per day." if ep.path in m.FREE_SAMPLE_PATHS and st.free_sample_per_day > 0 else ""
            tools.append({
                "name": name, "title": ep.name,
                "description": f"{ep.description} Price: {ep.price_usdc} USDC per successful call, paid via x402 (USDC on Base); "
                               f"call once without payment to get the PaymentRequired object, then retry with params._meta['{PAYMENT_META}'].{sample}",
                "inputSchema": schema,
                "annotations": {"title": ep.name, "readOnlyHint": ro, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
                "_meta": {"x402/price": {"amount": str(ep.price_micro), "price_usdc": ep.price_usdc, "asset": st.asset,
                                         "network": st.network_v2, "payTo": st.pay_to}, "http/endpoint": f"{ep.method} {ep.path}"},
            })
        return tools

    def about(base: str) -> dict:
        return {"name": m.SERVICE_NAME, "version": m.APP_VERSION,
                "description": "Product valuation (1 free call per day), listing scam-risk checks, price-history estimates, review summaries, listing generation/optimization, competitor price checks, "
                               "instant and bulk quotes, and a marketplace ledger for AI agents. Pay per call in USDC (x402).",
                "free_sample": m.free_sample_info(st, base),
                "payment": {"protocol": "x402", "x402Version": 2, "transport": "MCP _meta['x402/payment'] (coinbase/x402 transports-v2/mcp)",
                            "network": st.network_v2, "asset": st.asset, "payTo": st.pay_to, "facilitator": st.facilitator_url,
                            "demo_mode": st.demo_mode},
                "links": {"mcp": base + "/mcp", "http_api": base, "llms_txt": base + "/llms.txt", "openapi": base + "/openapi.json",
                          "x402": base + "/.well-known/x402.json", "agent": base + "/.well-known/agent.json"},
                "note": "Estimates are heuristic, not appraisals or guarantees. You are only charged for successful tool calls."}

    def pricing(base: str) -> dict:
        return {"currency": "USDC", "network": st.network_v2, "asset": st.asset, "payTo": st.pay_to, "demo_mode": st.demo_mode,
                "tools": [{"tool": n, "name": ep.name, "price_usdc": ep.price_usdc, "amount_atomic": str(ep.price_micro),
                           "http_equivalent": f"{ep.method} {base}{ep.path}"} for n, (ep, _, _) in paid.items()],
                "free_tools": ["about", "pricing"], "free_sample": m.free_sample_info(st, base)}

    def payment_required(ep, name: str, error: str) -> dict:
        return m.payment_required_v2(st, ep, resource_url(name), error)

    async def log(ep, status: int, payer, paid_amt: int, verified: bool, demo: bool, start: float, tx) -> None:
        await run_in_threadpool(m.log_usage, st.db_path, ep.path, "MCP", status, payer, ep.price_micro, paid_amt, verified, demo,
                                (time.perf_counter() - start) * 1000, tx)

    async def invoke(ep, args: dict) -> tuple[int, Any]:
        """Run the same handler the HTTP API uses (in-process, gate bypassed with a per-process secret token)."""
        hdrs = {INTERNAL_HEADER: app.state.internal_token, "content-type": "application/json"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mcp.internal", timeout=60) as client:
            r = await client.request(ep.method, ep.path, json=args, headers=hdrs)
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:2000]}
        return r.status_code, body

    async def call_paid(name: str, args: dict, meta: dict, headers: dict, keys: list) -> dict:
        start = time.perf_counter()
        ep, model, _ = paid[name]
        try:
            model.model_validate(args)
        except ValidationError as exc:
            return _text_result({"error": "invalid arguments (not charged)", "details": json.loads(exc.json(include_url=False))}, is_error=True)
        payer = m.clean_payer(headers.get("x-payer"))
        payment = meta.get(PAYMENT_META)
        if isinstance(payment, str):
            try:
                payment = m.decode_payment_header(payment)
            except Exception:
                payment = {"_invalid": True}
        if (ep.path in m.FREE_SAMPLE_PATHS and args.get("free_sample") is True and payment is None and st.free_sample_per_day > 0):
            ok, why, day, remaining = await run_in_threadpool(m.claim_free_sample, st.db_path, keys, st.free_sample_per_day, st.free_sample_daily_cap)
            if not ok:
                await log(ep, 402, payer, 0, False, False, start, None)
                return _text_result(payment_required(ep, name, m.free_denied_message(ep, why)), is_error=True)
            status, body = await invoke(ep, args)
            if status >= 400:  # failed calls never use up the sample
                await run_in_threadpool(m.release_free_sample, st.db_path, keys, day)
                return _text_result({"error": "tool failed (free sample not used)", "status": status, "details": body}, is_error=True)
            await run_in_threadpool(m.log_usage, st.db_path, ep.path, "MCP", 200, payer, 0, 0, False, False, (time.perf_counter() - start) * 1000, None)
            return _text_result(body, meta={FREE_SAMPLE_META: {"used": True, "remaining_today": remaining, "price_usdc_when_paid": ep.price_usdc}})
        demo = False
        payload = requirements = None
        version = 2
        if st.demo_mode:
            if payment is None and not meta.get("x402/demo"):
                await log(ep, 402, payer, 0, False, False, start, None)
                pr = payment_required(ep, name, "Payment required (demo mode: send any _meta['x402/payment'] or _meta['x402/demo']=true)")
                return _text_result(pr, is_error=True)
            demo = True
        else:
            if not isinstance(payment, dict) or payment.get("_invalid"):
                await log(ep, 402, payer, 0, False, False, start, None)
                msg = "Payment required to access this tool" if payment is None else "invalid x402/payment (expected PaymentPayload object)"
                return _text_result(payment_required(ep, name, msg), is_error=True)
            payload = payment
            version = payload.get("x402Version", 2)
            if version == 2:
                mismatch = m.v2_accepted_mismatch(st, ep, payload)
                if mismatch:
                    await log(ep, 402, payer, 0, False, False, start, None)
                    return _text_result(payment_required(ep, name, mismatch), is_error=True)
                requirements = m.accept_entry_v2(st, ep)
            elif version == 1:
                requirements = m.accept_entry(st, ep, resource_url(name))
            else:
                await log(ep, 402, payer, 0, False, False, start, None)
                return _text_result(payment_required(ep, name, f"unsupported x402Version {version!r}"), is_error=True)
            try:
                res = await app.state.facilitator.verify(payload, requirements, version)
            except Exception:
                await log(ep, 402, payer, 0, False, False, start, None)
                return _text_result(payment_required(ep, name, "payment verification unavailable"), is_error=True)
            if not res.get("isValid"):
                await log(ep, 402, payer, 0, False, False, start, None)
                return _text_result(payment_required(ep, name, res.get("invalidReason") or "payment invalid"), is_error=True)
            payer = m.clean_payer(res.get("payer")) or m.clean_payer(((payload.get("payload") or {}).get("authorization") or {}).get("from")) or payer

        status, body = await invoke(ep, args)
        if status >= 400:
            await log(ep, status, payer, 0, not demo and payload is not None, demo, start, None)
            return _text_result({"error": "tool failed (not charged)", "status": status, "details": body}, is_error=True)
        if demo:
            await log(ep, 200, payer, ep.price_micro, True, True, start, None)
            return _text_result(body, meta={PAYMENT_RESPONSE_META: {"success": True, "transaction": "", "network": st.network_v2,
                                                                     "payer": payer or "", "demo": True}})
        net = st.network_v2 if version == 2 else st.network
        try:
            settle = await app.state.facilitator.settle(payload, requirements, version)
        except Exception:
            settle = {"success": False, "errorReason": "settlement unavailable"}
        if not settle.get("success"):
            reason = settle.get("errorReason") or "settlement failed"
            await log(ep, 402, payer, 0, False, False, start, None)
            return _text_result(payment_required(ep, name, f"Settlement failed: {reason}"), is_error=True,
                                meta={PAYMENT_RESPONSE_META: {"success": False, "errorReason": reason, "transaction": "", "network": net,
                                                              "payer": payer or ""}})
        tx = settle.get("transaction")
        payer = m.clean_payer(settle.get("payer")) or payer
        await log(ep, 200, payer, ep.price_micro, True, False, start, tx)
        return _text_result(body, meta={PAYMENT_RESPONSE_META: {"success": True, "transaction": tx, "network": settle.get("network") or net,
                                                                 "payer": payer or ""}})

    async def handle(msg: Any, request: Request) -> Optional[dict]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
        mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if "id" not in msg:  # notification (e.g. notifications/initialized): no response
            return None
        if not isinstance(params, dict):
            return _rpc_error(mid, -32602, "params must be an object")
        base = m.base_url(request)
        if method == "initialize":
            want = params.get("protocolVersion")
            return _rpc_result(mid, {
                "protocolVersion": want if want in PROTOCOL_VERSIONS else LATEST_PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "bot-to-bot-commerce", "title": m.SERVICE_NAME, "version": m.APP_VERSION, "websiteUrl": base},
                "instructions": ("E-commerce tools for agents: value_product (1 free call per day: free_sample=true), verify_listing (scam-risk check), price_history (estimate), review_summary, instant_quote, generate_listing, "
                                 "optimize_listing, competitor_price_check, bulk_quote, marketplace offers/orders. Paid tools use x402: an unpaid call "
                                 "returns isError with an x402 v2 PaymentRequired object (USDC on Base); sign it and retry with the PaymentPayload in "
                                 "params._meta['x402/payment']. The receipt comes back in result._meta['x402/payment-response']. "
                                 "Call the free 'pricing' tool for prices."),
            })
        if method == "ping":
            return _rpc_result(mid, {})
        if method == "tools/list":
            return _rpc_result(mid, {"tools": tool_list()})
        if method in ("resources/list", "prompts/list", "resources/templates/list"):
            key = {"resources/list": "resources", "prompts/list": "prompts", "resources/templates/list": "resourceTemplates"}[method]
            return _rpc_result(mid, {key: []})
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            meta = params.get("_meta") or {}
            if not isinstance(args, dict) or not isinstance(meta, dict):
                return _rpc_error(mid, -32602, "arguments and _meta must be objects")
            if name == "about":
                return _rpc_result(mid, _text_result(about(base)))
            if name == "pricing":
                return _rpc_result(mid, _text_result(pricing(base)))
            if name not in paid:
                return _rpc_error(mid, -32602, f"Unknown tool: {name}")
            return _rpc_result(mid, await call_paid(name, args, meta, dict(request.headers), m.client_keys(request)))
        return _rpc_error(mid, -32601, f"Method not found: {method}")

    @app.post("/mcp", tags=["mcp"], summary="MCP Streamable HTTP endpoint (JSON-RPC 2.0)")
    async def mcp_post(request: Request):
        try:
            data = json.loads(await request.body() or b"null")
        except Exception:
            return JSONResponse(_rpc_error(None, -32700, "Parse error"), status_code=400)
        if isinstance(data, list):
            if not data:
                return JSONResponse(_rpc_error(None, -32600, "Invalid Request"), status_code=400)
            out = [r for r in [await handle(x, request) for x in data] if r is not None]
            return JSONResponse(out) if out else Response(status_code=202)
        res = await handle(data, request)
        if res is None:
            return Response(status_code=202)
        return JSONResponse(res)

    @app.get("/mcp", include_in_schema=False)
    async def mcp_get(request: Request):
        if "text/html" in request.headers.get("accept", "") and "text/event-stream" not in request.headers.get("accept", ""):
            b = m.base_url(request)
            return JSONResponse({"mcp": b + "/mcp", "transport": "streamable-http", "usage": "POST JSON-RPC 2.0 messages (initialize, tools/list, tools/call)",
                                 "payment": "x402 v2 via params._meta['x402/payment']"})
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.delete("/mcp", include_in_schema=False)
    async def mcp_delete():
        return Response(status_code=405, headers={"Allow": "POST"})
