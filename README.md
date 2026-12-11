# Bot-to-Bot Commerce API — Deploy & Launch

**Receiving wallet (USDC on Base):** `0xAC95D2e0Fdb30aD96f95DA90c02d5bfCFb8b19f9`

## Quick Local Test
```bash
pip install -r requirements.txt
uvicorn main:app --reload
# Open http://localhost:8000/docs
```

## Deploy in ~5 minutes (Railway recommended)
1. Push this folder to a GitHub repo (or use Railway's empty project + upload).
2. Create new project on [railway.app](https://railway.app) → Deploy from GitHub.
3. It will detect the Dockerfile. Set these variables in Railway dashboard:
   - `PAY_TO_ADDRESS=0xAC95D2e0Fdb30aD96f95DA90c02d5bfCFb8b19f9`
   - `PRICE_PER_CALL=0.05`
4. Deploy. Copy the public URL (e.g. `https://your-app.up.railway.app`).

## Alternative: Render.com
1. New Web Service → connect repo or use Blueprint with `render.yaml`.
2. Set env vars above. Deploy.

## After Deploy — First Revenue Steps
1. Test: `curl https://YOUR_URL/health`
2. Get a Coinbase CDP facilitator (portal.cdp.coinbase.com) for real mainnet settlement (optional but recommended).
3. List the live URL + `/.well-known/x402.json` on:
   - agentic.market
   - x402-list.com
4. Send a test $0.01 payment from any Base wallet to confirm USDC arrives at your Phantom address.

## Current Endpoints
- POST /v1/valuate
- POST /v1/generate-listing
- POST /v1/quote
- POST /v1/listings
- GET /v1/stats
- Discovery: /llms.txt , /agentic-instructions.md

Early revenue is usually small ($0–10/month) until agents discover it. Persistence is SQLite (single instance).
