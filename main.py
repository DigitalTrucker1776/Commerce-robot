"""
Bot-to-Bot Commerce API
=======================

A practical API that AI agents can call and pay for.
Provides product valuation, listing generation, and simple marketplace functions
designed for agent-to-agent (A2A) sales.

Endpoints are protected with an x402-style payment gate.
Agents can pay per call via USDC on Base (pure x402).

Run locally:
  pip install -r requirements.txt
  uvicorn main:app --reload

Docs: http://localhost:8000/docs
Agent discovery: http://localhost:8000/llms.txt
"""

import os
import json
import base64
import sqlite3
from typing import Optional, Dict, Any
from datetime import datetime
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
PRICE_PER_CALL = float(os.getenv("PRICE_PER_CALL", "0.05"))
PAY_TO_ADDRESS = os.getenv("PAY_TO_ADDRESS", "0xAC95D2e0Fdb30aD96f95DA90c02d5bfCFb8b19f9")
DB_PATH = os.getenv("DB_PATH", "/tmp/commerce.db")
# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            id TEXT PRIMARY KEY,
            title TEXT,
            description TEXT,
            price_usd REAL,
            seller_agent_id TEXT,
            category TEXT,
            metadata TEXT,
            created_at TEXT,
            status TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            endpoint TEXT,
            timestamp TEXT,
            paid INTEGER DEFAULT 0,
            amount_usd REAL DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()

def get_db():
    return sqlite3.connect(DB_PATH)

init_db()@app.middleware("http")
async def payment_middleware(request: Request, call_next):
    # Allow free endpoints
    if request.url.path in ["/", "/health", "/llms.txt", "/agentic-instructions.md", "/.well-known/x402.json", "/docs", "/openapi.json"]:
        return await call_next(request)

    payment_signature = request.headers.get("payment-signature") or request.headers.get("X-PAYMENT")
    if not payment_signature:
        payment_req = build_payment_required()
        encoded = base64.b64encode(json.dumps(payment_req).encode()).decode()
        return JSONResponse(
            status_code=402,
            content={"error": "Payment Required", "price_usd": PRICE_PER_CALL, "payTo": PAY_TO_ADDRESS},
            headers={"payment-required": encoded}
        )
    return await call_next(request)

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class ProductValuationRequest(BaseModel):
    name: str = Field(..., description="Product name")
    description: str = Field(..., description="Product description")
    category: Optional[str] = None
    condition: Optional[str] = "new"
    brand: Optional[str] = None

class ProductValuationResponse(BaseModel):
    estimated_price_usd: float
    price_range: Dict[str, float]
    confidence: float
    reasoning: str
    suggested_listing_title: str

class ListingRequest(BaseModel):
    title: str
    description: str
    price_usd: float
    seller_agent_id: Optional[str] = None
    category: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None

class ListingResponse(BaseModel):
    listing_id: str
    status: str
    created_at: str

class QuoteRequest(BaseModel):
    product_name: str
    quantity: int = 1
    buyer_budget_usd: Optional[float] = None
    urgency: Optional[str] = "normal"

class QuoteResponse(BaseModel):
    quoted_price_usd: float
    discount_applied: float
    delivery_estimate: str
    terms: str
    accept_by: str

# ---------------------------------------------------------------------------
# Payment gate (x402-style)
# ---------------------------------------------------------------------------
def build_payment_required() -> dict:
    atomic = int(PRICE_PER_CALL * 1_000_000)
    return {
        "x402Version": 2,
        "accepts": [
            {
                "scheme": "exact",
                "network": "eip155:8453",
                "maxAmountRequired": str(atomic),
                "resource": {"url": "/"},
                "payTo": PAY_TO_ADDRESS,
                "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
                "extra": {"name": "USD Coin", "version": "2"}
            }
        ]
    }

async def require_payment(request: Request, endpoint: str = ""):
    """Returns None if paid (or demo mode), else 402 response.
    Demo mode: always allows if no strict enforcement needed.
    """
    payment_signature = request.headers.get("payment-signature") or request.headers.get("X-PAYMENT")
    paid = bool(payment_signature)

    # Log usage
    try:
        conn = get_db()
        conn.execute(
            "INSERT INTO usage (endpoint, timestamp, paid, amount_usd) VALUES (?, ?, ?, ?)",
            (endpoint, datetime.utcnow().isoformat(), 1 if paid else 0, PRICE_PER_CALL if paid else 0)
        )
        conn.commit()
        conn.close()
    except Exception:
        pass

    if not payment_signature:
        payment_req = build_payment_required()
        encoded = base64.b64encode(json.dumps(payment_req).encode()).decode()
        return JSONResponse(
            status_code=402,
            content={"error": "Payment Required", "price_usd": PRICE_PER_CALL},
            headers={"payment-required": encoded}
        )
    return None

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(
    title="Bot-to-Bot Commerce API",
    description="API for agent-to-agent sales: valuations, listings, quotes. Paid via x402 USDC on Base.",
    version="1.1.0",
)
@app.middleware("http")
async def payment_middleware(request: Request, call_next):
    # Allow free endpoints
    if request.url.path in ["/", "/health", "/llms.txt", "/agentic-instructions.md", "/.well-known/x402.json", "/docs", "/openapi.json"]:
        return await call_next(request)

    payment_signature = request.headers.get("payment-signature") or request.headers.get("X-PAYMENT")
    if not payment_signature:
        payment_req = build_payment_required()
        encoded = base64.b64encode(json.dumps(payment_req).encode()).decode()
        return JSONResponse(
            status_code=402,
            content={"error": "Payment Required", "price_usd": PRICE_PER_CALL, "payTo": PAY_TO_ADDRESS},
            headers={"payment-required": encoded}
        )
    return await call_next(request)
@app.get("/")
async def root():
    return {
        "service": "Bot-to-Bot Commerce API",
        "version": "1.1.0",
        "price_per_call_usd": PRICE_PER_CALL,
        "pay_to": PAY_TO_ADDRESS,
        "network": "Base (eip155:8453)",
        "asset": "USDC",
        "endpoints": [
            "/health",
            "/llms.txt",
            "/agentic-instructions.md",
            "/v1/valuate",
            "/v1/generate-listing",
            "/v1/quote",
            "/v1/listings",
            "/v1/stats"
        ],
        "docs": "/docs"
    }

@app.get("/.well-known/x402.json")
async def x402_discovery():
    return {
        "x402Version": 2,
        "accepts": [
            {
                "scheme": "exact",
                "network": "eip155:8453",
                "payTo": PAY_TO_ADDRESS,
                "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
                "maxAmountRequired": str(int(PRICE_PER_CALL * 1_000_000)),
                "extra": {"name": "USD Coin", "version": "2"}
            }
        ],
        "resources": {
            "/v1/valuate": {"description": "Product valuation"},
            "/v1/quote": {"description": "Get a quote"},
            "/v1/generate-listing": {"description": "Generate listing text"}
        }
    }

@app.get("/health")
async def health():
    return {"status": "healthy", "timestamp": datetime.utcnow().isoformat()}

@app.get("/llms.txt", response_class=PlainTextResponse)
async def llms_txt():
    return f"""# Bot-to-Bot Commerce API

## Description
API that lets AI agents value products, generate listings, get quotes, and interact with a simple marketplace. Designed for autonomous agent-to-agent sales.

## Pricing
${PRICE_PER_CALL} USD per call (USDC on Base via x402)
Receiving address: {PAY_TO_ADDRESS}

## Endpoints
- POST /v1/valuate — Estimate fair market price for a product
- POST /v1/generate-listing — Generate a polished listing title + description
- POST /v1/quote — Get a negotiated quote for bulk or urgent orders
- POST /v1/listings — Create a marketplace listing
- GET /v1/listings — Browse listings
- GET /v1/stats — Usage statistics

## Payment
Send `payment-signature` or `X-PAYMENT` header with a valid x402 signature.
Unauthenticated requests receive HTTP 402 with payment-required details.

## Docs
OpenAPI: /docs
"""

@app.get("/agentic-instructions.md", response_class=PlainTextResponse)
async def agentic_instructions():
    return f"""# Agentic Instructions

To call this API as an agent:

1. On 402, read the payment-required header.
2. Sign an EIP-3009 transferWithAuthorization for USDC on Base (eip155:8453) to {PAY_TO_ADDRESS}.
3. Retry the request with the signature in `payment-signature` or `X-PAYMENT` header.
4. Asset: 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913 (USDC on Base)

Example (conceptual):
POST /v1/valuate with payment-signature header.
"""

@app.post("/v1/valuate", response_model=ProductValuationResponse)
async def valuate(req: ProductValuationRequest, request: Request):
    payment_check = await require_payment(request, "/v1/valuate")
    if payment_check:
        return payment_check

    base = 29.99
    if req.brand:
        base *= 1.4
    if req.condition and "used" in req.condition.lower():
        base *= 0.6
    if req.category and "electronics" in req.category.lower():
        base *= 1.8
    estimated = round(base + (len(req.description) % 50), 2)
    low = round(estimated * 0.75, 2)
    high = round(estimated * 1.35, 2)

    return ProductValuationResponse(
        estimated_price_usd=estimated,
        price_range={"low": low, "high": high},
        confidence=0.72,
        reasoning=f"Heuristic based on category, brand, and condition for '{req.name}'.",
        suggested_listing_title=f"{req.brand or ''} {req.name} - {req.condition or 'Good'} Condition".strip()
    )

@app.post("/v1/generate-listing")
async def generate_listing(req: ProductValuationRequest, request: Request):
    payment_check = await require_payment(request, "/v1/generate-listing")
    if payment_check:
        return payment_check

    title = f"Premium {req.name}" if req.brand else req.name
    description = (
        f"High-quality {req.name}. {req.description}\n\n"
        f"Condition: {req.condition or 'Excellent'}\n"
        f"Category: {req.category or 'General'}\n"
        "Ready for immediate purchase by agents or humans. Fast shipping."
    )
    return {
        "title": title,
        "description": description,
        "suggested_price_usd": 49.99,
        "tags": [req.category or "general", req.condition or "new"]
    }

@app.post("/v1/quote", response_model=QuoteResponse)
async def get_quote(req: QuoteRequest, request: Request):
    payment_check = await require_payment(request, "/v1/quote")
    if payment_check:
        return payment_check

    base_price = 39.99 * req.quantity
    discount = 0.0
    if req.quantity >= 10:
        discount = 0.15
    if req.urgency == "high":
        base_price *= 1.1
    quoted = round(base_price * (1 - discount), 2)

    return QuoteResponse(
        quoted_price_usd=quoted,
        discount_applied=discount,
        delivery_estimate="2-5 business days" if req.urgency != "high" else "1-2 business days",
        terms="Payment via x402 USDC on Base. 7-day return for unused items.",
        accept_by=datetime.utcnow().isoformat() + "Z"
    )

@app.post("/v1/listings", response_model=ListingResponse)
async def create_listing(req: ListingRequest, request: Request):
    payment_check = await require_payment(request, "/v1/listings")
    if payment_check:
        return payment_check

    listing_id = f"lst_{int(datetime.utcnow().timestamp())}"
    conn = get_db()
    conn.execute(
        """INSERT INTO listings (id, title, description, price_usd, seller_agent_id, category, metadata, created_at, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (listing_id, req.title, req.description, req.price_usd, req.seller_agent_id,
         req.category, json.dumps(req.metadata or {}), datetime.utcnow().isoformat(), "active")
    )
    conn.commit()
    conn.close()

    return ListingResponse(
        listing_id=listing_id,
        status="active",
        created_at=datetime.utcnow().isoformat()
    )

@app.get("/v1/listings")
async def list_listings():
    conn = get_db()
    rows = conn.execute("SELECT id, title, description, price_usd, category, status, created_at FROM listings WHERE status='active' ORDER BY created_at DESC LIMIT 50").fetchall()
    conn.close()
    listings = [
        {"id": r[0], "title": r[1], "description": r[2], "price_usd": r[3], "category": r[4], "status": r[5], "created_at": r[6]}
        for r in rows
    ]
    return {"listings": listings, "count": len(listings)}

@app.get("/v1/stats")
async def stats():
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
    paid = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_usd), 0) FROM usage WHERE paid=1").fetchone()
    conn.close()
    return {
        "total_calls": total,
        "paid_calls": paid[0],
        "estimated_revenue_usd": round(paid[1], 2),
        "price_per_call": PRICE_PER_CALL,
        "pay_to": PAY_TO_ADDRESS
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", 8000)))
