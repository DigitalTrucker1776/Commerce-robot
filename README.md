# Bot-to-Bot Commerce API

Pay-per-call (USDC, x402) product valuation (1 free call per day), price-history estimates, review summaries, listing generation/optimization, competitor price checks, quotes, bulk quotes and a simple marketplace ledger for AI agents. FastAPI + SQLite.

## Run locally
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # DEMO_MODE=true by default
set -a; source .env; set +a
uvicorn main:app --reload
pytest -q                       # run the test suite
```
Try it (demo mode simulates payment; no funds move):
```bash
curl -i -X POST localhost:8000/v1/value -H 'Content-Type: application/json' -d '{"title":"iPhone 13","category":"smartphones","brand":"Apple","condition":"good","age_months":36,"original_price_usd":799}'   # -> 402
curl -X POST localhost:8000/v1/value -H 'X-Demo-Payment: test' -H 'X-Payer: my-agent' -H 'Content-Type: application/json' -d '{"title":"iPhone 13","category":"smartphones","brand":"Apple","condition":"good","age_months":36,"original_price_usd":799}'
```
Discovery: `/llms.txt`, `/pricing`, `/.well-known/x402.json`, `/.well-known/agent.json`, `/docs`, `/health`.

## Going live (real money)
1. Set `DEMO_MODE=false`, `PAY_TO_ADDRESS` (defaults to 0xAC95...19f9), `ADMIN_API_KEY` (long random string), `PUBLIC_BASE_URL` (your https URL).
2. **Facilitator:** the default `https://x402.org/facilitator` is a testnet facilitator (Base Sepolia). For Base mainnet, point `X402_FACILITATOR_URL` at a mainnet facilitator (e.g. Coinbase CDP) and supply any auth it requires. Test first with `X402_NETWORK=base-sepolia` and test USDC.
3. Persist the SQLite file on a volume (`DB_PATH=/data/commerce.db`). Run a **single instance** (SQLite).
4. Verify with a real x402 client (small amount) that a call settles and shows up in `/v1/stats` with `real_revenue_usdc`.

### Railway
New project -> Deploy from GitHub repo (Dockerfile auto-detected). Add a Volume mounted at `/data`, set env vars above, generate a public domain. Railway sets `PORT`.
### Render
New Web Service -> Docker. Add a Disk mounted at `/data` (paid plan needed for persistence). Set env vars; health check path `/health`.
### Fly.io
`fly launch` (uses the Dockerfile; internal port 8000), `fly volumes create data --size 1`, add `[mounts] source="data" destination="/data"` to fly.toml, `fly secrets set PAY_TO_ADDRESS=... ADMIN_API_KEY=...`, keep 1 machine.

## Pricing (USDC per successful call; edit the `ENDPOINTS` table in main.py)
See `/pricing`. You are not charged for 4xx/5xx responses (settlement happens only after a successful response).

## Honest caveats
- Valuations are heuristics + optional caller comps, not appraisals; marketplace endpoints record offers/orders but do not move goods or escrow funds.
- Nevermined: only metadata is advertised (env vars); a verification hook is not implemented.
- No rate limiting built in; add a reverse proxy/WAF before heavy public traffic. Early revenue is typically small.


## MCP server (v2.1)

The same paid tools are available to MCP clients at `POST /mcp` (Streamable HTTP, JSON-RPC 2.0) on the same service:
`https://bot-to-bot-commerce-api-production-062d0e16.up.railway.app/mcp`.

- Tools: value_product, verify_listing, price_history, review_summary, instant_quote, generate_listing, optimize_listing, competitor_price_check, bulk_quote,
  create_marketplace_offer, place_marketplace_order, plus free `about` and `pricing`.
- Payment follows the x402 MCP transport (coinbase/x402 specs/transports-v2/mcp.md): an unpaid `tools/call` returns
  `isError: true` with the x402 v2 PaymentRequired in `structuredContent`; retry with the PaymentPayload in
  `params._meta["x402/payment"]`; the settlement receipt is returned in `result._meta["x402/payment-response"]`.
  Failed tool calls are never settled.
- `server.json` describes this remote server for the official MCP registry (not yet published).

## New endpoint: POST /v1/verify-listing (0.015 USDC)

Scam/fraud risk score (0-100) for a marketplace listing: price-vs-market anomaly, red-flag phrases, risky payment methods,
off-platform contact, seller history and missing details, with reasons and recommendations. Heuristic screening only.


### v2.1.1
- GET and HEAD on paid POST routes return the same HTTP 402 challenge as POST (PAYMENT-REQUIRED header; GET body has the v2 object plus
  v1 fields), so directory probes are not rejected with 405. They never run the paid logic or settle. GET /v1/marketplace/offers stays a free read.
- `/.well-known/mcp.json`: MCP server discovery document (name, description, /mcp URL, streamable-http, tools summary, x402 payment info).


## v2.2.0

### Free sample call
Every client gets **1 free call per day** to `POST /v1/value` (the matching MCP tool is `value_product`). After that the normal x402 payment (402) applies.
- It is opt-in, so crawlers and directory probes still see the normal 402: HTTP clients repeat the POST with header `X-Free-Sample: 1` (or `?free_sample=1`) and **no** payment header; MCP clients call `value_product` with `arguments.free_sample=true`.
- Every 402 for /v1/value carries `X-Free-Sample-Available: true` and `X-Free-Sample-How` headers (the JSON body stays the pure x402 v2 object).
- Limits: per client IP per UTC day (stored hashed in the SQLite table `free_calls` at `DB_PATH`); an optional `X-Client-Id` header adds a second key but can never widen the IP limit. Failed (4xx/5xx) calls do not use up the sample.
- Settings (optional env vars): `FREE_SAMPLE_PER_DAY` (default 1, 0 disables) and `FREE_SAMPLE_DAILY_CAP` (global free calls per day, default 500, 0 = no cap).
- `/v1/stats` reports `free_sample_calls_today` and `free_sample_calls_last_7_days`; free calls are logged with quoted/paid = 0, so revenue figures are unaffected.

### New paid endpoints (0.015 USDC each; also MCP tools `price_history` and `review_summary`)
- `POST /v1/price-history`: product name or URL (+ optional condition, category, brand, age_months, original_price_usd, comps, history_months, forecast_months) -> **estimated** price range and month-by-month trend (history and short forecast) from the same depreciation model as /v1/value. It is a model, not observed sales data: nothing is looked up or invented, a URL is only read as text (never fetched), and every response is labelled as an estimate.
- `POST /v1/review-summary`: review texts you send (strings or {text, rating, title}) -> sentiment, pros, cons, themes and a summary using local keyword heuristics (no LLM, no external calls). It analyses only the reviews you supply and cannot tell whether they are genuine.
