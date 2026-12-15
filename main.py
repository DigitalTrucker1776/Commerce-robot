"""Bot-to-Bot Commerce API - x402-ready FastAPI service.

Product valuation, listing generation/optimization, quotes, bulk quotes, competitor price checks and a
simple marketplace ledger for AI agents, paid per call in USDC via the x402 protocol.

Run locally:  uvicorn main:app --reload      (DEMO_MODE=true by default)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Iterator, Literal, Optional, Union

import httpx
from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

import listing as listing_mod
import mcp_server
import price_history as price_history_mod
import pricing_tools
import review_summary as review_mod
import risk as risk_mod
from valuation import ENGINE_VERSION, normalize_category, normalize_condition, value_item

log = logging.getLogger("commerce")
APP_VERSION = "2.2.0"
USDC_DECIMALS = 6
MAX_BODY_BYTES = 256 * 1024
DEFAULT_PAY_TO = "0xAC95D2e0Fdb30aD96f95DA90c02d5bfCFb8b19f9"  # owner's Base receiving address (override with PAY_TO_ADDRESS)
USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
USDC_BASE_SEPOLIA = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
# x402 v2 uses CAIP-2 network ids; v1 uses short names.
CAIP2_BY_NETWORK = {"base": "eip155:8453", "base-sepolia": "eip155:84532"}
NETWORK_BY_CAIP2 = {v: k for k, v in CAIP2_BY_NETWORK.items()}
SERVICE_NAME = "Bot-to-Bot Commerce API"  # x402 v2 resource.serviceName (<= 32 printable ASCII chars)
SERVICE_TAGS = ["ecommerce", "valuation", "pricing", "fraud-detection", "marketplace"]
MAX_TIMEOUT_SECONDS = 60
FAVICON_ICO = base64.b64decode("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")


# =============================================================== settings
def _bool(v: Optional[str], default: bool) -> bool:
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")


def _int(v: Optional[str], default: int) -> int:
    try:
        return max(0, int(str(v).strip()))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    db_path: str
    demo_mode: bool = True
    pay_to: str = DEFAULT_PAY_TO
    network: str = "base"
    asset: str = USDC_BASE
    asset_name: str = "USD Coin"
    asset_version: str = "2"
    facilitator_url: str = "https://x402.org/facilitator"
    facilitator_api_key: Optional[str] = None
    admin_api_key: Optional[str] = None
    public_base_url: Optional[str] = None
    nevermined_api_key: Optional[str] = None
    nevermined_plan_id: Optional[str] = None
    nevermined_agent_id: Optional[str] = None
    free_sample_per_day: int = 1  # free /v1/value calls per client per UTC day (0 disables)
    free_sample_daily_cap: int = 500  # global ceiling on free calls per UTC day (0 = no cap)
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_env(cls, **overrides: Any) -> "Settings":
        e = os.environ
        network = e.get("X402_NETWORK", "base").strip() or "base"
        network = NETWORK_BY_CAIP2.get(network, network)  # accept "eip155:8453" too
        default_asset = USDC_BASE_SEPOLIA if network == "base-sepolia" else USDC_BASE
        s = cls(
            db_path=e.get("DB_PATH") or str(Path(__file__).resolve().parent / "commerce.db"),
            demo_mode=_bool(e.get("DEMO_MODE"), True),
            pay_to=(e.get("PAY_TO_ADDRESS") or DEFAULT_PAY_TO).strip(),
            network=network,
            asset=(e.get("X402_ASSET") or default_asset).strip(),
            asset_name="USDC" if network == "base-sepolia" else "USD Coin",
            facilitator_url=(e.get("X402_FACILITATOR_URL") or "https://x402.org/facilitator").rstrip("/"),
            facilitator_api_key=e.get("X402_FACILITATOR_API_KEY") or None,
            admin_api_key=e.get("ADMIN_API_KEY") or None,
            public_base_url=(e.get("PUBLIC_BASE_URL") or "").rstrip("/") or None,
            nevermined_api_key=e.get("NEVERMINED_API_KEY") or None,
            nevermined_plan_id=e.get("NEVERMINED_PLAN_ID") or None,
            nevermined_agent_id=e.get("NEVERMINED_AGENT_ID") or None,
            free_sample_per_day=_int(e.get("FREE_SAMPLE_PER_DAY"), 1),
            free_sample_daily_cap=_int(e.get("FREE_SAMPLE_DAILY_CAP"), 500),
        )
        for k, v in overrides.items():
            setattr(s, k, v)
        s.validate()
        return s

    @property
    def network_v2(self) -> str:
        """CAIP-2 network id used by x402 v2 (e.g. eip155:8453 for Base mainnet)."""
        return CAIP2_BY_NETWORK.get(self.network, self.network)

    def validate(self) -> None:
        if not ADDRESS_RE.match(self.pay_to):
            raise RuntimeError("PAY_TO_ADDRESS must be a 0x-prefixed 40-hex-character address")
        if self.demo_mode:
            self.warnings.append("DEMO_MODE=true: any X-Demo-Payment header is accepted WITHOUT verifying payment. Never deploy publicly this way if you expect real revenue.")
        else:
            if "x402.org" in self.facilitator_url and self.network == "base":
                self.warnings.append("The public x402.org facilitator is a testnet facilitator; for Base mainnet use a mainnet facilitator (e.g. Coinbase CDP) via X402_FACILITATOR_URL.")
            if not self.admin_api_key:
                self.warnings.append("ADMIN_API_KEY is not set: /v1/stats is publicly readable.")


# ================================================================ pricing
@dataclass(frozen=True)
class Endpoint:
    method: str
    path: str
    price_micro: int  # USDC base units (6 decimals)
    name: str
    description: str
    example: dict
    aliases: tuple = ()

    @property
    def price_usdc(self) -> str:
        return format(Decimal(self.price_micro) / Decimal(10 ** USDC_DECIMALS), "f")


_ITEM_EX = {"title": "Apple iPhone 13 128GB", "category": "smartphones", "brand": "Apple", "condition": "good", "age_months": 36,
            "original_price_usd": 799, "has_original_box": True, "has_accessories": True}

# >>> CENTRAL PRICING TABLE - edit prices here (USDC base units: 10000 = 0.01 USDC) <<<
ENDPOINTS: list[Endpoint] = [
    Endpoint("POST", "/v1/value", 10_000, "Product valuation", "Low/mid/high value, quick-sale price, optimal list price, confidence and itemized factors.",
             {**_ITEM_EX, "comps": [{"price": 310, "sold": True, "days_ago": 12}]}, aliases=("/v1/valuation",)),
    Endpoint("POST", "/v1/verify-listing", 15_000, "Listing scam-risk check",
             "Fraud/scam risk score (0-100) for a marketplace listing: price-vs-market anomaly, red-flag phrases, risky payment methods, off-platform contact, seller history and missing details, with reasons and next steps.",
             {"title": "Apple iPhone 15 Pro 256GB brand new sealed", "category": "smartphones", "brand": "Apple", "condition": "new",
              "price_usd": 220, "market_price_usd": 900, "description": "Moving overseas, must go today. Pay by Zelle or gift cards, text me on WhatsApp.",
              "payment_methods": ["zelle"], "seller_account_age_days": 3, "seller_feedback_count": 0, "photo_count": 1, "platform": "facebook"}),
    Endpoint("POST", "/v1/price-history", 15_000, "Price history estimate",
             "ESTIMATED price range and month-by-month price trend (past and short forecast) for a product name or URL and condition, from a transparent depreciation model. Not observed sales data.",
             {"product": "Apple iPhone 13 128GB", "condition": "good", "age_months": 36, "original_price_usd": 799, "history_months": 12, "forecast_months": 3}),
    Endpoint("POST", "/v1/review-summary", 15_000, "Review summary",
             "Pros, cons, sentiment and a short summary of review texts you supply (local keyword heuristics, no LLM; optional star ratings).",
             {"product": "Sony WH-1000XM4", "reviews": [{"text": "Great sound and the battery lasts all week.", "rating": 5},
                                                         {"text": "Comfortable, but the price is too high.", "rating": 4},
                                                         "Stopped charging after three months and support was slow."], "max_points": 5}),
    Endpoint("POST", "/v1/generate-listing", 20_000, "Listing generator", "Create a marketplace-ready title, bullet description, tags and suggested price.",
             {**_ITEM_EX, "platform": "ebay", "features": ["Battery health 88%"]}, aliases=("/v1/listing",)),
    Endpoint("POST", "/v1/quote", 10_000, "Instant quote", "Persisted instant-offer quote valid for a limited time, plus valuation summary.",
             {**_ITEM_EX, "ttl_hours": 24}, aliases=("/v1/quotes",)),
    Endpoint("POST", "/v1/competitor-price-check", 30_000, "Competitor price check",
             "Min/median/max, market percentile, undercut/premium positioning, net margin after fees and a recommended price.",
             {"product": {"title": "Sony WH-1000XM4", "category": "audio", "condition": "good"}, "platform": "ebay",
              "competitor_offers": [{"price": 150, "shipping_usd": 0}, 165, 172.5, 140], "my_price_usd": 160, "cost_usd": 95,
              "shipping_cost_usd": 8, "strategy": "balanced"}),
    Endpoint("POST", "/v1/optimize-listing", 25_000, "Listing optimization",
             "SEO/conversion score (0-100), issues, optimized title and bullet description, keyword tags, pricing and trust tips.",
             {"title": "sony headphones wow!!", "description": "Great headphones, work well.", "category": "audio", "condition": "good", "price_usd": 120, "platform": "ebay"}),
    Endpoint("POST", "/v1/bulk-quote", 50_000, "Bulk quote", "Value up to 50 line items with volume/bundle adjustments, resale total and liquidation payout; persisted.",
             {"items": [{**_ITEM_EX, "quantity": 2}, {"title": "Nike Air Max 90 size 10", "category": "shoes", "brand": "Nike", "condition": "good", "quantity": 1}]}),
    Endpoint("POST", "/v1/marketplace/offers", 5_000, "Create marketplace offer", "List an item for sale on the agent marketplace ledger.",
             {"seller_id": "agent-123", "title": "Used Kindle Paperwhite", "category": "electronics", "condition": "good", "price_usd": 55, "quantity": 1}),
    Endpoint("POST", "/v1/marketplace/orders", 10_000, "Place marketplace order", "Reserve stock on an open offer and record an order (settlement of goods happens off-platform).",
             {"offer_id": "<offer id>", "buyer_id": "agent-456", "quantity": 1}),
]
# Paid paths that also offer a free daily sample call (1 per client per UTC day; opt in with header X-Free-Sample: 1, or MCP argument free_sample=true).
FREE_SAMPLE_PATHS = {"/v1/value"}
FREE_ENDPOINTS = [
    ("GET", "/", "Service index"), ("GET", "/health", "Health check"), ("GET", "/pricing", "Pricing catalog (JSON, or HTML for browsers)"),
    ("GET", "/llms.txt", "LLM-readable catalog"), ("GET", "/.well-known/x402.json", "x402 payment discovery"),
    ("GET", "/.well-known/x402", "x402scan discovery fan-out"), ("GET", "/favicon.ico", "Icon"),
    ("GET", "/.well-known/agent.json", "Agent discovery manifest"), ("GET", "/.well-known/mcp.json", "MCP server discovery (for MCP directories such as mcpub.dev)"), ("POST", "/mcp", "MCP server (Streamable HTTP); paid tools use x402 via _meta"), ("GET", "/v1/stats", "Usage & revenue stats (X-Admin-Key if ADMIN_API_KEY set)"),
    ("GET", "/v1/marketplace/offers", "Browse open marketplace offers"), ("GET", "/v1/marketplace/orders/{order_id}", "Fetch an order"),
    ("GET", "/v1/quotes/{quote_id}", "Fetch a quote"), ("GET", "/v1/bulk-quotes/{quote_id}", "Fetch a bulk quote"),
    ("GET", "/v1/listings/{listing_id}", "Fetch a generated listing"),
]
PRICE_BY_ROUTE: dict[tuple[str, str], Endpoint] = {}
for _e in ENDPOINTS:
    PRICE_BY_ROUTE[(_e.method, _e.path)] = _e
    for _a in _e.aliases:
        PRICE_BY_ROUTE[(_e.method, _a)] = _e

# Paths that are legitimately free to read with GET (directories check these and expect 200).
FREE_GET_PATHS = {p for m, p, _ in FREE_ENDPOINTS if m == "GET"}
# Paid POST paths (incl. aliases) that answer GET/HEAD probes with the 402 challenge instead of 405.
PROBE_ROUTE: dict[str, Endpoint] = {}
for (_m, _p), _e in PRICE_BY_ROUTE.items():
    if _m == "POST" and _p not in FREE_GET_PATHS:
        PROBE_ROUTE[_p] = _e


# ================================================================ database
SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, platform TEXT, title TEXT, category TEXT,
  condition TEXT, price_cents INTEGER, payload_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quotes (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, title TEXT, category TEXT,
  condition TEXT, offer_cents INTEGER, mid_cents INTEGER, status TEXT NOT NULL DEFAULT 'open', payload_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bulk_quotes (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, item_count INTEGER, unit_count INTEGER,
  resale_total_cents INTEGER, payout_cents INTEGER, payload_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS valuations (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, source TEXT NOT NULL, title TEXT, category TEXT,
  brand TEXT, condition TEXT, low_cents INTEGER, mid_cents INTEGER, high_cents INTEGER, confidence REAL, payload_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS offers (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, seller_id TEXT NOT NULL, title TEXT NOT NULL,
  category TEXT, condition TEXT, description TEXT, price_cents INTEGER NOT NULL, quantity INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open');
CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, offer_id TEXT NOT NULL REFERENCES offers(id),
  buyer_id TEXT NOT NULL, quantity INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL, total_cents INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending_settlement');
CREATE TABLE IF NOT EXISTS usage_log (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, endpoint TEXT NOT NULL,
  method TEXT NOT NULL, status_code INTEGER NOT NULL, payer TEXT, quoted_usdc_atomic INTEGER NOT NULL DEFAULT 0,
  paid_usdc_atomic INTEGER NOT NULL DEFAULT 0, payment_verified INTEGER NOT NULL DEFAULT 0, demo INTEGER NOT NULL DEFAULT 0,
  latency_ms REAL, tx_hash TEXT);
CREATE TABLE IF NOT EXISTS free_calls (client_key TEXT NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (client_key, day));
CREATE INDEX IF NOT EXISTS idx_usage_endpoint ON usage_log(endpoint);
CREATE INDEX IF NOT EXISTS idx_usage_payer ON usage_log(payer);
CREATE INDEX IF NOT EXISTS idx_offers_cat ON offers(category, status);
CREATE INDEX IF NOT EXISTS idx_valuations_cat ON valuations(category);
"""


def init_db(path: str) -> None:
    Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


@contextmanager
def connect(path: str) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cents(x: float) -> int:
    return int(round(float(x) * 100))


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def atomic_to_usdc(a: int) -> float:
    return round(a / 10 ** USDC_DECIMALS, 6)


def record_valuation(conn: sqlite3.Connection, source: str, item: dict, v: dict) -> str:
    vid = new_id("val")
    conn.execute(
        "INSERT INTO valuations (id, created_at, source, title, category, brand, condition, low_cents, mid_cents, high_cents, confidence, payload_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (vid, now_iso(), source, item.get("title"), v["category"], item.get("brand"), v["condition"], cents(v["low"]), cents(v["mid"]),
         cents(v["high"]), v["confidence"], json.dumps(v)))
    return vid


# ============================================================ free sample
def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _hash_key(kind: str, value: str) -> str:
    """Client keys are stored hashed (no raw IPs or client ids in the database)."""
    return kind + ":" + hashlib.sha256(("commerce-free-sample-v1|" + kind + "|" + value).encode()).hexdigest()[:24]


def client_keys(request: Request) -> list[str]:
    """Identity keys for the free daily sample: always the network IP (as resolved by uvicorn --proxy-headers); plus an
    optional X-Client-Id. A caller needs ALL its keys unused, so a client id can never widen the per-IP limit."""
    ip = (request.client.host if request.client else "") or "unknown"
    keys = [_hash_key("ip", ip)]
    cid = clean_payer(request.headers.get("x-client-id"))
    if cid:
        keys.append(_hash_key("cid", cid))
    return keys


def claim_free_sample(path: str, keys: list[str], per_day: int, daily_cap: int, day: Optional[str] = None) -> tuple[bool, str, str, int]:
    """Atomically take one free call for every key. Returns (ok, reason, day, remaining_for_this_client)."""
    day = day or _today()
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM free_calls WHERE day < date(?, '-7 day')", (day,))
            g = conn.execute("SELECT count FROM free_calls WHERE client_key = '*' AND day = ?", (day,)).fetchone()
            if daily_cap > 0 and g and g[0] >= daily_cap:
                conn.execute("ROLLBACK")
                return False, "global", day, 0
            used = 0
            for k in keys:
                row = conn.execute("SELECT count FROM free_calls WHERE client_key = ? AND day = ?", (k, day)).fetchone()
                if row and row[0] >= per_day:
                    conn.execute("ROLLBACK")
                    return False, "client", day, 0
                used = max(used, row[0] if row else 0)
            for k in keys + ["*"]:
                conn.execute("INSERT INTO free_calls (client_key, day, count) VALUES (?, ?, 1)"
                             " ON CONFLICT(client_key, day) DO UPDATE SET count = count + 1", (k, day))
            conn.execute("COMMIT")
            return True, "ok", day, max(per_day - used - 1, 0)
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def release_free_sample(path: str, keys: list[str], day: str) -> None:
    """Give the free call back (used when the call failed validation or errored, so a bad request never burns the sample)."""
    try:
        with connect(path) as c:
            for k in keys + ["*"]:
                c.execute("UPDATE free_calls SET count = MAX(count - 1, 0) WHERE client_key = ? AND day = ?", (k, day))
    except Exception:
        log.exception("failed to release free sample")


def free_sample_info(st: "Settings", base: str = "") -> dict:
    return {"available": st.free_sample_per_day > 0, "per_client_per_day": st.free_sample_per_day, "resets": "00:00 UTC",
            "endpoint": f"POST {base}/v1/value", "mcp_tool": "value_product",
            "how": "HTTP: repeat the same POST with header 'X-Free-Sample: 1' (no payment header). MCP: call value_product with arguments.free_sample=true. "
                   "Opt-in so crawlers and probes still see the normal 402. After the daily sample is used, the normal x402 payment applies.",
            "limits": "Keyed by network IP (and X-Client-Id if sent); a global daily cap protects the service. Failed (4xx/5xx) calls do not use up the sample."}


def free_denied_message(ep: "Endpoint", why: str) -> str:
    if why == "global":
        return f"Today's free samples for {ep.path} are used up service-wide; payment of {ep.price_usdc} USDC is required (free samples reset at 00:00 UTC)."
    return f"The free daily sample for {ep.path} was already used by this client; payment of {ep.price_usdc} USDC is required (resets at 00:00 UTC)."


# ================================================================ models
class Comp(BaseModel):
    price: float = Field(gt=0, le=10_000_000)
    condition: Optional[str] = Field(None, max_length=30)
    sold: bool = True
    days_ago: Optional[float] = Field(None, ge=0, le=3650)


class Item(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    category: str = Field("general", max_length=60)
    brand: Optional[str] = Field(None, max_length=80)
    brand_tier: Optional[Literal["luxury", "premium", "mainstream", "budget"]] = None
    condition: str = Field("good", max_length=30)
    age_months: Optional[float] = Field(None, ge=0, le=1200)
    original_price_usd: Optional[float] = Field(None, gt=0, le=10_000_000)
    has_original_box: bool = False
    has_accessories: bool = False
    has_manual: bool = False
    is_working: bool = True
    demand: Optional[Literal["low", "medium", "high"]] = None
    comps: list[Comp] = Field(default_factory=list, max_length=100)

    @field_validator("condition")
    @classmethod
    def _cond(cls, v: str) -> str:
        return normalize_condition(v)

    def item_dict(self) -> dict:
        return self.model_dump(exclude={"comps"})

    def comps_list(self) -> list[dict]:
        return [c.model_dump() for c in self.comps]


class ValueRequest(Item):
    free_sample: bool = Field(False, description="Claim today's free sample call (1 per client per UTC day) instead of paying. HTTP clients may send header 'X-Free-Sample: 1' instead.")

    def item_dict(self) -> dict:
        return self.model_dump(exclude={"comps", "free_sample"})


class ListingRequest(Item):
    platform: str = Field("general", max_length=40)
    description: Optional[str] = Field(None, max_length=5000)
    features: list[str] = Field(default_factory=list, max_length=20)
    includes: list[str] = Field(default_factory=list, max_length=20)
    attributes: dict[str, str] = Field(default_factory=dict)


class QuoteRequest(Item):
    ttl_hours: int = Field(24, ge=1, le=168)


class BulkLine(Item):
    quantity: int = Field(1, ge=1, le=100)


class BulkQuoteRequest(BaseModel):
    items: list[BulkLine] = Field(min_length=1, max_length=50)


class ProductRef(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    category: str = Field("general", max_length=60)
    brand: Optional[str] = Field(None, max_length=80)
    condition: str = Field("good", max_length=30)

    @field_validator("condition")
    @classmethod
    def _cond(cls, v: str) -> str:
        return normalize_condition(v)


class CompetitorOffer(BaseModel):
    price: float = Field(gt=0, le=10_000_000)
    shipping_usd: float = Field(0.0, ge=0, le=100_000)
    seller: Optional[str] = Field(None, max_length=100)
    condition: Optional[str] = Field(None, max_length=30)


class CompetitorRequest(BaseModel):
    product: ProductRef
    competitor_offers: list[Union[CompetitorOffer, float]] = Field(default_factory=list, max_length=500)
    use_marketplace_comps: bool = False
    platform: str = Field("general", max_length=40)
    my_price_usd: Optional[float] = Field(None, gt=0, le=10_000_000)
    cost_usd: Optional[float] = Field(None, ge=0, le=10_000_000)
    shipping_cost_usd: float = Field(0.0, ge=0, le=100_000)
    shipping_charged_usd: float = Field(0.0, ge=0, le=100_000)
    min_margin_pct: float = Field(10.0, ge=0, le=90)
    strategy: Literal["fast_sale", "balanced", "max_margin"] = "balanced"
    fee_pct: Optional[float] = Field(None, ge=0, lt=1, description="override platform fee, e.g. 0.13")
    fee_fixed_usd: Optional[float] = Field(None, ge=0, le=1000)


class OptimizeRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: Optional[str] = Field(None, max_length=10000)
    category: str = Field("general", max_length=60)
    brand: Optional[str] = Field(None, max_length=80)
    condition: str = Field("good", max_length=30)
    price_usd: Optional[float] = Field(None, gt=0, le=10_000_000)
    platform: str = Field("general", max_length=40)
    age_months: Optional[float] = Field(None, ge=0, le=1200)
    original_price_usd: Optional[float] = Field(None, gt=0, le=10_000_000)
    features: list[str] = Field(default_factory=list, max_length=20)
    includes: list[str] = Field(default_factory=list, max_length=20)
    attributes: dict[str, str] = Field(default_factory=dict)
    comps: list[Comp] = Field(default_factory=list, max_length=100)

    @field_validator("condition")
    @classmethod
    def _cond(cls, v: str) -> str:
        return normalize_condition(v)


class VerifyListingRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: Optional[str] = Field(None, max_length=10000)
    price_usd: Optional[float] = Field(None, gt=0, le=10_000_000)
    market_price_usd: Optional[float] = Field(None, gt=0, le=10_000_000, description="known market/typical sold price; otherwise estimated")
    category: str = Field("general", max_length=60)
    brand: Optional[str] = Field(None, max_length=80)
    condition: str = Field("good", max_length=30)
    age_months: Optional[float] = Field(None, ge=0, le=1200)
    original_price_usd: Optional[float] = Field(None, gt=0, le=10_000_000)
    comps: list[Comp] = Field(default_factory=list, max_length=100)
    platform: str = Field("general", max_length=40)
    payment_methods: list[str] = Field(default_factory=list, max_length=20)
    seller_account_age_days: Optional[float] = Field(None, ge=0, le=100_000)
    seller_feedback_count: Optional[int] = Field(None, ge=0, le=100_000_000)
    seller_rating_pct: Optional[float] = Field(None, ge=0, le=100)
    seller_location: Optional[str] = Field(None, max_length=120)
    ships_from: Optional[str] = Field(None, max_length=120)
    photo_count: Optional[int] = Field(None, ge=0, le=1000)
    uses_stock_photos: bool = False
    listing_url: Optional[str] = Field(None, max_length=2000)

    @field_validator("condition")
    @classmethod
    def _cond(cls, v: str) -> str:
        return normalize_condition(v)


class PriceHistoryRequest(BaseModel):
    product: str = Field(min_length=2, max_length=500, description="Product name (e.g. 'Apple iPhone 13 128GB') or a product page URL. A URL is only read as text; the page is never fetched.")
    condition: str = Field("good", max_length=30)
    category: Optional[str] = Field(None, max_length=60)
    brand: Optional[str] = Field(None, max_length=80)
    age_months: Optional[float] = Field(None, ge=0, le=1200, description="months since this model was released (default assumed: 24)")
    original_price_usd: Optional[float] = Field(None, gt=0, le=10_000_000)
    history_months: int = Field(12, ge=1, le=60)
    forecast_months: int = Field(3, ge=0, le=12)
    comps: list[Comp] = Field(default_factory=list, max_length=100)

    @field_validator("condition")
    @classmethod
    def _cond(cls, v: str) -> str:
        return normalize_condition(v)

    @field_validator("product")
    @classmethod
    def _product(cls, v: str) -> str:
        v = v.strip()
        if re.match(r"^https?:", v, re.I):
            price_history_mod.name_from_url(v)  # raises ValueError (-> 422) when no product name can be derived
        elif len(v) < 2:
            raise ValueError("product must be at least 2 characters")
        return v


class ReviewIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    rating: Optional[float] = Field(None, ge=0, le=5, description="optional star rating 0-5")
    title: Optional[str] = Field(None, max_length=200)


class ReviewSummaryRequest(BaseModel):
    reviews: list[Union[ReviewIn, Annotated[str, Field(min_length=1, max_length=5000)]]] = Field(min_length=1, max_length=200,
                                                                                               description="review texts (strings) or objects with text/rating/title")
    product: Optional[str] = Field(None, max_length=200)
    max_points: int = Field(5, ge=1, le=10)


class OfferIn(BaseModel):
    seller_id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    category: str = Field("general", max_length=60)
    condition: str = Field("good", max_length=30)
    description: Optional[str] = Field(None, max_length=3000)
    price_usd: float = Field(gt=0, le=10_000_000)
    quantity: int = Field(1, ge=1, le=100_000)

    @field_validator("condition")
    @classmethod
    def _cond(cls, v: str) -> str:
        return normalize_condition(v)


class OrderIn(BaseModel):
    offer_id: str = Field(min_length=1, max_length=64)
    buyer_id: str = Field(min_length=1, max_length=120)
    quantity: int = Field(1, ge=1, le=100_000)


# ============================================================== x402 layer
def base_url(request: Request) -> str:
    st: Settings = request.app.state.settings
    return st.public_base_url or str(request.base_url).rstrip("/")


def _json_type(v) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "string"


def output_schema(ep: Endpoint) -> dict:
    """x402 v1 Bazaar discovery block (outputSchema.input/output) so indexers (Coinbase Bazaar, PayAI, x402scan,
    x402-list) and agents can see how to call the endpoint before paying. Example values come from the pricing table."""
    body_fields = {k: {"type": _json_type(v), "description": f"example: {json.dumps(v)[:80]}"} for k, v in ep.example.items()}
    return {
        "input": {"type": "http", "method": ep.method, "discoverable": True, "bodyType": "json", "bodyFields": body_fields,
                  "example": ep.example},
        "output": {"type": "json", "description": ep.description, "contentType": "application/json"},
    }


def accept_entry(st: Settings, ep: Endpoint, resource: str) -> dict:
    return {
        "scheme": "exact", "network": st.network, "maxAmountRequired": str(ep.price_micro), "resource": resource,
        "description": f"{ep.name}: {ep.description}", "mimeType": "application/json", "payTo": st.pay_to,
        "maxTimeoutSeconds": MAX_TIMEOUT_SECONDS, "asset": st.asset, "extra": {"name": st.asset_name, "version": st.asset_version},
        "outputSchema": output_schema(ep),
    }


def accept_entry_v2(st: Settings, ep: Endpoint) -> dict:
    """x402 v2 PaymentRequirements (scheme exact, CAIP-2 network, amount in atomic units)."""
    return {"scheme": "exact", "network": st.network_v2, "amount": str(ep.price_micro), "asset": st.asset, "payTo": st.pay_to,
            "maxTimeoutSeconds": MAX_TIMEOUT_SECONDS, "extra": {"name": st.asset_name, "version": st.asset_version}}


def resource_info(ep: Endpoint, url: str) -> dict:
    return {"url": url, "description": f"{ep.name}: {ep.description}", "mimeType": "application/json",
            "serviceName": SERVICE_NAME, "tags": SERVICE_TAGS}


def payment_required_v2(st: Settings, ep: Endpoint, url: str, error: Optional[str] = None) -> dict:
    """x402 v2 PaymentRequired object (sent base64-encoded in the PAYMENT-REQUIRED header and as the JSON body)."""
    body: dict = {"x402Version": 2}
    if error:
        body["error"] = error
    body.update({"resource": resource_info(ep, url), "accepts": [accept_entry_v2(st, ep)], "extensions": {"bazaar": bazaar_extension(ep)}})
    return body


def b64json(obj: dict) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def bazaar_extension(ep: Endpoint) -> dict:
    """x402 'bazaar' discovery extension (info + JSON schema), as read by x402scan / CDP Bazaar / PayAI indexers."""
    body_schema = {"type": "object", "properties": {k: {"type": _json_type(v)} for k, v in ep.example.items()}}
    return {"info": {"input": {"type": "http", "method": ep.method, "bodyType": "json", "body": ep.example},
                     "output": {"type": "json", "example": {"note": ep.description}}},
            "schema": {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
                       "properties": {"input": {"type": "object", "properties": {
                           "type": {"type": "string", "const": "http"}, "method": {"type": "string", "enum": [ep.method]},
                           "bodyType": {"type": "string", "enum": ["json"]}, "body": body_schema},
                           "required": ["type", "method", "bodyType", "body"], "additionalProperties": False},
                           "output": {"type": "object", "properties": {"type": {"type": "string"}, "example": {"type": "object", "description": ep.description}}, "required": ["type"]}},
                       "required": ["input"]}}


def challenge_response(request: Request, ep: Endpoint, error: str, legacy_v1: bool = False,
                       payment_response: Optional[dict] = None) -> JSONResponse:
    """402 challenge. x402 v2 is canonical: base64 PaymentRequired in the PAYMENT-REQUIRED header, and the same v2 object
    as the JSON body. v1 requirements are kept under body["x402v1"] for legacy clients. When the client paid with a v1
    X-PAYMENT header (legacy_v1=True) the body is the v1 shape instead, so v1 clients see the format they speak."""
    st: Settings = request.app.state.settings
    resource = base_url(request) + request.url.path
    v2 = payment_required_v2(st, ep, resource, error)
    v1 = {"x402Version": 1, "error": error, "accepts": [accept_entry(st, ep, resource)], "extensions": {"bazaar": bazaar_extension(ep)}}
    if legacy_v1:
        body = v1
    else:
        body = dict(v2)
        body["x402v1"] = {"x402Version": 1, "accepts": v1["accepts"]}
    headers_extra: dict = {}
    if ep.path in FREE_SAMPLE_PATHS and st.free_sample_per_day > 0:
        # headers only: the JSON body must stay exactly the x402 v2 PaymentRequired object
        headers_extra["X-Free-Sample-Available"] = "true"
        headers_extra["X-Free-Sample-How"] = "repeat this POST with header X-Free-Sample: 1 and no payment header (1 free call per client per UTC day); MCP: value_product free_sample=true"
    if st.demo_mode:
        body["demo_mode"] = {"enabled": True, "how": "Send header 'X-Demo-Payment: any-value' (and optionally 'X-Payer: <wallet>') to simulate payment. No funds move."}
    headers = {
        "PAYMENT-REQUIRED": b64json(v2),
        "X-Payment-Required": "true", "X-Price-USDC": ep.price_usdc, "X-Price-Atomic": str(ep.price_micro),
        "X-Payment-Network": st.network, "X-Payment-Asset": st.asset, "X-Pay-To": st.pay_to,
        "Link": '</.well-known/x402.json>; rel="payment-info", </pricing>; rel="describedby"', "Cache-Control": "no-store",
    }
    headers.update(headers_extra)
    if payment_response is not None and not legacy_v1:
        headers["PAYMENT-RESPONSE"] = b64json(payment_response)
    return JSONResponse(body, status_code=402, headers=headers)


class HttpFacilitator:
    """Thin client for an x402 facilitator (/verify and /settle)."""

    def __init__(self, st: Settings):
        self.url, self.key = st.facilitator_url, st.facilitator_api_key

    async def _post(self, action: str, payload: dict) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(f"{self.url}/{action}", json=payload, headers=headers)
            r.raise_for_status()
            return r.json()

    async def verify(self, payment_payload: dict, requirements: dict, version: int = 1) -> dict:
        return await self._post("verify", {"x402Version": version, "paymentPayload": payment_payload, "paymentRequirements": requirements})

    async def settle(self, payment_payload: dict, requirements: dict, version: int = 1) -> dict:
        return await self._post("settle", {"x402Version": version, "paymentPayload": payment_payload, "paymentRequirements": requirements})


def v2_accepted_mismatch(st: Settings, ep: Endpoint, payload: dict) -> Optional[str]:
    """Reject a v2 payload whose 'accepted' requirements are not exactly ours (cheap pre-check before the facilitator)."""
    acc = payload.get("accepted")
    if not isinstance(acc, dict):
        return "PAYMENT-SIGNATURE payload is missing 'accepted'"
    want = accept_entry_v2(st, ep)
    if str(acc.get("scheme")) != "exact" or str(acc.get("network")) != want["network"]:
        return "unsupported scheme or network (expected exact on " + want["network"] + ")"
    if str(acc.get("payTo", "")).lower() != st.pay_to.lower() or str(acc.get("asset", "")).lower() != st.asset.lower():
        return "payment payTo/asset does not match requirements"
    if str(acc.get("amount")) != want["amount"]:
        return "payment amount does not match requirements"
    return None


def decode_payment_header(value: str) -> dict:
    pad = "=" * (-len(value) % 4)
    return json.loads(base64.b64decode(value + pad).decode())


def clean_payer(v: Optional[str]) -> Optional[str]:
    if not v:
        return None
    v = re.sub(r"[^\w.:@\-]", "", v.strip())[:100]
    return v or None


@dataclass
class PaymentState:
    verified: bool = False
    demo: bool = False
    payer: Optional[str] = None
    payload: Optional[dict] = None
    requirements: Optional[dict] = None
    tx_hash: Optional[str] = None
    version: int = 1
    free: bool = False
    free_keys: list = field(default_factory=list)
    free_day: str = ""
    free_remaining: int = 0


# ============================================================== usage log
def log_usage(path: str, endpoint: str, method: str, status: int, payer: Optional[str], quoted: int, paid: int,
              verified: bool, demo: bool, latency_ms: float, tx: Optional[str]) -> None:
    try:
        with connect(path) as c:
            c.execute(
                "INSERT INTO usage_log (created_at, endpoint, method, status_code, payer, quoted_usdc_atomic, paid_usdc_atomic,"
                " payment_verified, demo, latency_ms, tx_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (now_iso(), endpoint, method, status, payer, quoted, paid, int(verified), int(demo), round(latency_ms, 2), tx))
    except Exception:  # never let logging break a response
        log.exception("failed to write usage log")


# ================================================================== app
def create_app(settings: Optional[Settings] = None) -> FastAPI:
    st = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(st.db_path)
        for w in st.warnings:
            log.warning(w)
        yield

    app = FastAPI(
        title="Bot-to-Bot Commerce API", version=APP_VERSION, lifespan=lifespan,
        description="Pay-per-call product valuation, listing, pricing-intelligence and marketplace services for AI agents (x402 / USDC).")
    app.state.settings = st
    app.state.facilitator = HttpFacilitator(st)
    app.state.internal_token = secrets.token_hex(32)

    def custom_openapi():
        """OpenAPI enriched for x402 indexers (x402scan 'Become Discoverable' spec): info.x-guidance, optional
        contact email (CONTACT_EMAIL env, omitted if unset), x-payment-info + 402 response on paid operations,
        security [] on free operations."""
        if app.openapi_schema:
            return app.openapi_schema
        from fastapi.openapi.utils import get_openapi
        schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
        info = schema.setdefault("info", {})
        info["x-guidance"] = (
            "Pay-per-call e-commerce intelligence for AI agents. POST JSON to a paid endpoint, receive HTTP 402 with x402 payment "
            "requirements (x402 v2: base64 PaymentRequired in the PAYMENT-REQUIRED header, USDC on Base eip155:8453), pay, then retry with the "
            "PAYMENT-SIGNATURE header (legacy x402 v1 X-PAYMENT also accepted). Start with POST /v1/value (product/collectible "
            "valuation: low/mid/high value, quick-sale and list price, confidence) or POST /v1/verify-listing (scam/fraud risk score for a "
            "listing). New in 2.2: POST /v1/price-history (ESTIMATED price trend) and POST /v1/review-summary (pros/cons/sentiment of reviews you send). "
            "Try /v1/value free once per day per client (header X-Free-Sample: 1). Other endpoints: /v1/generate-listing, "
            "/v1/optimize-listing, /v1/competitor-price-check, /v1/quote, /v1/bulk-quote, /v1/marketplace/offers and /v1/marketplace/orders. "
            "Valuations are heuristic estimates, not appraisals. Catalog: /llms.txt, /pricing, /.well-known/x402.json. "
            "MCP clients: the same tools are available at POST /mcp (Streamable HTTP) with x402 payment in params._meta['x402/payment'].")
        contact = os.environ.get("CONTACT_EMAIL", "").strip()
        if contact:
            info["contact"] = {"email": contact}
        by_path = {e.path: e for e in ENDPOINTS}
        for path, ops in schema.get("paths", {}).items():
            for method, op in ops.items():
                ep = by_path.get(path)
                if ep and method.upper() == ep.method:
                    op["x-payment-info"] = {"price": {"mode": "fixed", "currency": "USD", "amount": f"{Decimal(ep.price_micro) / Decimal(10 ** USDC_DECIMALS):.6f}"},
                                            "protocols": [{"x402": {}}]}
                    op["summary"] = ep.name
                    op["description"] = ep.description
                    op.setdefault("responses", {})["402"] = {"description": "Payment Required: x402 v2 PaymentRequired (base64 JSON) in the PAYMENT-REQUIRED header; same object as JSON body",
                                                          "headers": {"PAYMENT-REQUIRED": {"description": "base64-encoded x402 v2 PaymentRequired", "schema": {"type": "string"}}}}
                elif isinstance(op, dict) and "responses" in op:
                    op["security"] = []
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                       expose_headers=["PAYMENT-REQUIRED", "PAYMENT-RESPONSE", "X-PAYMENT-RESPONSE", "X-Price-USDC", "X-Payment-Mode"])

    # ------------------------------------------------------------- gate
    @app.middleware("http")
    async def gate(request: Request, call_next):
        internal = request.headers.get(mcp_server.INTERNAL_HEADER)
        if internal and hmac.compare_digest(internal, app.state.internal_token):
            return await call_next(request)  # in-process MCP tool call: payment and logging handled by mcp_server
        _m, _p = request.method, request.url.path.rstrip("/") or "/"
        probe = PROBE_ROUTE.get(_p) if _m in ("GET", "HEAD") else None
        if probe is not None:
            start = time.perf_counter()
            error = (f"Payment required: {probe.name} costs {probe.price_usdc} USDC per call. Send POST {probe.path} with a JSON body; "
                     "a 402 from POST gives the payment requirements, then retry the POST with the PAYMENT-SIGNATURE header "
                     "(legacy x402 v1: X-PAYMENT). GET and HEAD only advertise the requirements and never run or charge the service.")
            response = challenge_response(request, probe, error, legacy_v1=bool(request.headers.get("x-payment")) and not request.headers.get("payment-signature"))
            response.headers["Allow"] = "POST, GET, HEAD"
            response.headers["X-Price-USDC"] = probe.price_usdc
            if _m == "HEAD":
                response = Response(status_code=402, headers=dict(response.headers), media_type="application/json")
            await run_in_threadpool(log_usage, st.db_path, probe.path, _m, 402, clean_payer(request.headers.get("x-payer")),
                                    probe.price_micro, 0, False, False, (time.perf_counter() - start) * 1000, None)
            return response
        start = time.perf_counter()
        method, path = _m, _p
        ep = PRICE_BY_ROUTE.get((method, path))
        quoted = ep.price_micro if ep else 0
        pay = PaymentState()
        pay.payer = clean_payer(request.headers.get("x-payer") or request.headers.get("x-wallet-address"))
        endpoint_label = ep.path if ep else "(rejected)"
        response: Optional[Response] = None

        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_BODY_BYTES:
            resp = JSONResponse({"error": "request body too large", "max_bytes": MAX_BODY_BYTES}, status_code=413)
            await run_in_threadpool(log_usage, st.db_path, endpoint_label, method, 413, pay.payer, quoted, 0, False, False,
                                    (time.perf_counter() - start) * 1000, None)
            return resp

        if ep:
            sig_hdr = request.headers.get("payment-signature")
            x_pay = request.headers.get("x-payment")
            raw = sig_hdr or x_pay
            if (ep.path in FREE_SAMPLE_PATHS and not raw and st.free_sample_per_day > 0 and not (st.demo_mode and request.headers.get("x-demo-payment"))
                    and (_bool(request.headers.get("x-free-sample"), False) or _bool(request.query_params.get("free_sample"), False))):
                keys = client_keys(request)
                ok, why, day, remaining = await run_in_threadpool(claim_free_sample, st.db_path, keys, st.free_sample_per_day, st.free_sample_daily_cap)
                if ok:
                    pay.free, pay.free_keys, pay.free_day, pay.free_remaining = True, keys, day, remaining
                else:
                    response = challenge_response(request, ep, free_denied_message(ep, why))
            if pay.free or response is not None:
                pass
            elif st.demo_mode:
                demo_hdr = request.headers.get("x-demo-payment")
                if demo_hdr or raw:
                    pay.verified, pay.demo = True, True
                    if raw and not pay.payer:
                        try:
                            auth = decode_payment_header(raw).get("payload", {}).get("authorization", {})
                            pay.payer = clean_payer(auth.get("from"))
                        except Exception:
                            pass
            elif raw:
                hdr_name = "PAYMENT-SIGNATURE" if sig_hdr else "X-PAYMENT"
                legacy = not sig_hdr
                try:
                    pay.payload = decode_payment_header(raw)
                    if not isinstance(pay.payload, dict):
                        raise ValueError("not an object")
                except Exception:
                    response = challenge_response(request, ep, f"invalid {hdr_name} header (expected base64-encoded JSON)", legacy_v1=legacy)
                if response is None:
                    pv = pay.payload.get("x402Version", 2 if sig_hdr else 1)
                    if pv == 2:
                        pay.version, legacy = 2, False
                        mismatch = v2_accepted_mismatch(st, ep, pay.payload)
                        if mismatch:
                            response = challenge_response(request, ep, mismatch)
                        pay.requirements = accept_entry_v2(st, ep)
                    elif pv == 1:
                        pay.version, legacy = 1, True
                        pay.requirements = accept_entry(st, ep, base_url(request) + request.url.path)
                    else:
                        response = challenge_response(request, ep, f"unsupported x402Version {pv!r} (use 2, or 1 for legacy)", legacy_v1=legacy)
                if response is None:
                    try:
                        res = await app.state.facilitator.verify(pay.payload, pay.requirements, pay.version)
                    except Exception as exc:
                        log.warning("facilitator verify failed: %s", exc)
                        response = challenge_response(request, ep, "payment verification unavailable", legacy_v1=legacy)
                    else:
                        if res.get("isValid"):
                            pay.verified = True
                            pay.payer = clean_payer(res.get("payer")) or clean_payer(
                                (pay.payload.get("payload") or {}).get("authorization", {}).get("from")) or pay.payer
                        else:
                            response = challenge_response(request, ep, res.get("invalidReason") or "payment invalid", legacy_v1=legacy)
            if not pay.verified and not pay.free and response is None:
                response = challenge_response(request, ep, "PAYMENT-SIGNATURE header is required")

        paid = 0
        if response is None:
            try:
                response = await call_next(request)
            except Exception:
                log.exception("unhandled error")
                response = JSONResponse({"error": "internal server error"}, status_code=500)
            if pay.free:
                if response.status_code >= 400:  # a failed call never uses up the sample
                    await run_in_threadpool(release_free_sample, st.db_path, pay.free_keys, pay.free_day)
                    pay.free = False
                else:
                    response.headers["X-Free-Sample"] = "used"
                    response.headers["X-Free-Sample-Remaining"] = str(pay.free_remaining)
            if ep and pay.verified and response.status_code < 400:
                if pay.demo:
                    paid = ep.price_micro
                    response.headers["X-Payment-Mode"] = "demo"
                else:
                    try:
                        settle = await app.state.facilitator.settle(pay.payload, pay.requirements, pay.version)
                    except Exception as exc:
                        log.warning("facilitator settle failed: %s", exc)
                        settle = {"success": False, "errorReason": "settlement unavailable"}
                    net = st.network_v2 if pay.version == 2 else st.network
                    if settle.get("success"):
                        paid = ep.price_micro
                        pay.tx_hash = settle.get("transaction")
                        pay.payer = clean_payer(settle.get("payer")) or pay.payer
                        receipt = {"success": True, "transaction": pay.tx_hash, "network": settle.get("network") or net, "payer": pay.payer}
                        response.headers["PAYMENT-RESPONSE" if pay.version == 2 else "X-PAYMENT-RESPONSE"] = b64json(receipt)
                    else:
                        reason = settle.get("errorReason") or "settlement failed"
                        response = challenge_response(request, ep, reason, legacy_v1=pay.version == 1, payment_response={
                            "success": False, "errorReason": reason, "transaction": "", "network": net, "payer": pay.payer or ""})
                        pay.verified = False
            if ep:
                response.headers["X-Price-USDC"] = ep.price_usdc

        route = request.scope.get("route")
        label = ep.path if ep else (getattr(route, "path", None) or "(unmatched)")
        await run_in_threadpool(log_usage, st.db_path, label, method, response.status_code, pay.payer, 0 if pay.free else quoted, paid, pay.verified,
                                pay.demo, (time.perf_counter() - start) * 1000, pay.tx_hash)
        return response

    # ---------------------------------------------------------- helpers
    def db(request: Request):
        return connect(request.app.state.settings.db_path)

    def get_row(request: Request, table: str, rid: str) -> dict:
        with db(request) as c:
            row = c.execute(f"SELECT * FROM {table} WHERE id = ?", (rid,)).fetchone()  # table is a fixed internal literal
        if not row:
            raise HTTPException(404, f"{table[:-1]} not found")
        return dict(row)

    # -------------------------------------------------------- free routes
    @app.get("/health", tags=["free"])
    def health(request: Request):
        s: Settings = request.app.state.settings
        ok = True
        try:
            with db(request) as c:
                c.execute("SELECT 1").fetchone()
        except Exception:
            ok = False
        return JSONResponse({"status": "ok" if ok else "degraded", "version": APP_VERSION, "engine_version": ENGINE_VERSION,
                             "demo_mode": s.demo_mode, "network": s.network, "database": "ok" if ok else "error",
                             "warnings": s.warnings}, status_code=200 if ok else 503)

    @app.get("/", tags=["free"])
    def index(request: Request):
        return {"name": "Bot-to-Bot Commerce API", "version": APP_VERSION, "docs": "/docs", "llms_txt": "/llms.txt", "pricing": "/pricing",
                "x402": "/.well-known/x402.json", "agent": "/.well-known/agent.json", "mcp": "/mcp", "demo_mode": request.app.state.settings.demo_mode}

    def catalog(request: Request) -> dict:
        s: Settings = request.app.state.settings
        b = base_url(request)
        return {
            "currency": "USDC", "network": s.network, "asset": s.asset, "payTo": s.pay_to, "demo_mode": s.demo_mode,
            "facilitator": s.facilitator_url, "x402Version": 2, "x402Versions": [2, 1], "network_v2": s.network_v2,
            "payment_headers": {"v2": "PAYMENT-SIGNATURE", "v1": "X-PAYMENT"},
            "mcp": {"url": b + "/mcp", "transport": "streamable-http", "payment_meta_key": "x402/payment", "discovery": b + "/.well-known/mcp.json"},
            "endpoints": [{"method": e.method, "path": e.path, "url": b + e.path, "name": e.name, "description": e.description,
                           "price_usdc": e.price_usdc, "price_atomic": str(e.price_micro), "aliases": list(e.aliases), "example_request": e.example}
                          for e in ENDPOINTS],
            "free_endpoints": [{"method": m, "path": p, "description": d} for m, p, d in FREE_ENDPOINTS],
            "free_sample": free_sample_info(s, b),
            "note": "Prices are per successful call. Calls that fail validation (4xx/5xx) are not charged.",
        }

    @app.get("/pricing", tags=["free"])
    def pricing(request: Request):
        cat = catalog(request)
        if "text/html" in request.headers.get("accept", "") and "json" not in request.headers.get("accept", ""):
            rows = "".join(f"<tr><td>{e['method']}</td><td><code>{e['path']}</code></td><td>{e['name']}</td><td>{e['price_usdc']}</td><td>{e['description']}</td></tr>"
                           for e in cat["endpoints"])
            html = (f"<html><head><title>Pricing</title></head><body style='font-family:sans-serif;max-width:900px;margin:2em auto'>"
                    f"<h1>Bot-to-Bot Commerce API - Pricing</h1><p>Pay per call in USDC on {cat['network']} via x402. Machine-readable: "
                    f"<a href='/.well-known/x402.json'>/.well-known/x402.json</a> | <a href='/llms.txt'>/llms.txt</a></p>"
                    f"<table border='1' cellpadding='6' cellspacing='0'><tr><th>Method</th><th>Path</th><th>Name</th><th>USDC</th><th>Description</th></tr>{rows}</table>"
                    f"<p>Free: health, pricing, discovery files, stats(admin), marketplace browsing and lookups.</p>"
                    f"<p><b>Free sample:</b> {cat['free_sample']['per_client_per_day']} free call per client per day to <code>POST /v1/value</code> "
                    f"(send header <code>X-Free-Sample: 1</code>; MCP tool value_product with <code>free_sample=true</code>). After that the normal x402 payment applies.</p></body></html>")
            return HTMLResponse(html)
        return cat

    @app.get("/.well-known/x402.json", tags=["free"])
    def x402_manifest(request: Request):
        s: Settings = request.app.state.settings
        b = base_url(request)
        resources = []
        for e in ENDPOINTS:
            resources.append({"resource": b + e.path, "method": e.method, "type": "http", "x402Version": 2,
                              "resourceInfo": resource_info(e, b + e.path), "accepts": [accept_entry_v2(s, e)],
                              "extensions": {"bazaar": bazaar_extension(e)},
                              "x402v1": {"x402Version": 1, "accepts": [accept_entry(s, e, b + e.path)]},
                              "metadata": {"name": e.name, "price_usdc": e.price_usdc}})
        return {"x402Version": 2, "x402Versions": [2, 1], "name": SERVICE_NAME, "network": s.network_v2, "networkV1": s.network,
                "asset": s.asset, "payTo": s.pay_to, "facilitator": s.facilitator_url, "demo_mode": s.demo_mode,
                "payment_headers": {"v2": "PAYMENT-SIGNATURE", "v1": "X-PAYMENT"},
                "mcp": {"url": b + "/mcp", "transport": "streamable-http", "x402": "params._meta['x402/payment'] (x402 v2 MCP transport)"},
                "free_sample": free_sample_info(s, b),
                "resources": resources}

    @app.get("/.well-known/x402", tags=["free"])
    def x402_fanout(request: Request):
        """x402scan discovery fan-out (compatibility format)."""
        b = base_url(request)
        return {"version": 1, "resources": [b + e.path for e in ENDPOINTS],
                "instructions": "POST JSON to a resource to receive an x402 v2 402 challenge (PAYMENT-REQUIRED header)."}

    @app.get("/.well-known/mcp.json", tags=["free"])
    def mcp_manifest(request: Request):
        s: Settings = request.app.state.settings
        b = base_url(request)
        name_for = {p: mcp_server.TOOL_MAP[p][0] for p in mcp_server.TOOL_MAP}
        tools = [{"name": "about", "description": "Free. What this server does and how x402 payment works over MCP.", "free": True},
                 {"name": "pricing", "description": "Free. Every paid tool with its USDC price.", "free": True}]
        tools += [{"name": name_for[e.path], "description": e.description, "free": False, "price_usdc": e.price_usdc,
                   "http_equivalent": f"{e.method} {b}{e.path}",
                   **({"free_sample": "1 free call per client per day: set arguments.free_sample=true"} if e.path in FREE_SAMPLE_PATHS and s.free_sample_per_day > 0 else {})}
                  for e in ENDPOINTS if e.path in name_for]
        return {
            "name": "bot-to-bot-commerce", "title": SERVICE_NAME, "version": APP_VERSION,
            "description": "Pay-per-call e-commerce tools for AI agents: product valuation (1 free call per day), listing scam-risk checks, price-history estimates, review summaries, "
                           "listing generation and optimization, competitor price checks, instant and bulk quotes, and a marketplace ledger. Paid tools use x402 (USDC on Base).",
            "url": b + "/mcp", "mcp_endpoint": b + "/mcp", "transport": "streamable-http", "transports": ["streamable-http"],
            "protocolVersions": mcp_server.PROTOCOL_VERSIONS,
            "server": {"name": "bot-to-bot-commerce", "version": APP_VERSION, "homepage": b, "repository": "https://github.com/DigitalTrucker1776/Commerce-robot",
                       "endpoints": {"streamable-http": b + "/mcp"}},
            "authentication": {"type": "x402", "required_for": "paid tools", "x402Version": 2, "network": s.network_v2, "asset": s.asset,
                               "currency": "USDC", "payTo": s.pay_to,
                               "how": "An unpaid tools/call returns isError with an x402 v2 PaymentRequired object; retry with the PaymentPayload in params._meta['x402/payment']."},
            "free_sample": free_sample_info(s, b),
            "tools": tools, "documentation": {"llms_txt": b + "/llms.txt", "openapi": b + "/openapi.json", "pricing": b + "/pricing",
                                               "server_json": "https://github.com/DigitalTrucker1776/Commerce-robot/blob/main/server.json"},
        }

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(FAVICON_ICO, media_type="image/x-icon", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/.well-known/agent.json", tags=["free"])
    def agent_manifest(request: Request):
        s: Settings = request.app.state.settings
        b = base_url(request)
        payments: list[dict] = [{"protocol": "x402", "scheme": "exact", "network": s.network, "asset": s.asset, "currency": "USDC",
                                 "network_v2": s.network_v2, "x402Versions": [2, 1], "payTo": s.pay_to, "discovery": b + "/.well-known/x402.json"}]
        if s.nevermined_api_key or s.nevermined_plan_id:
            payments.append({"protocol": "nevermined", "plan_id": s.nevermined_plan_id, "agent_id": s.nevermined_agent_id,
                             "status": "metadata-only: verification hook not enabled in this build"})
        return {
            "schema_version": "1.0", "name": "Bot-to-Bot Commerce API", "version": APP_VERSION,
            "description": "Product valuation (1 free call per day), price-history estimates, review summaries, listing scam checks, listing generation/optimization, competitor price checks, instant and bulk quotes, and a marketplace ledger for AI agents. Pay per call in USDC (x402).",
            "free_sample": free_sample_info(s, b),
            "url": b, "mcp": {"url": b + "/mcp", "transport": "streamable-http", "payment": "x402 v2 via params._meta['x402/payment']"},
            "documentation": b + "/docs", "openapi": b + "/openapi.json", "llms_txt": b + "/llms.txt", "pricing": b + "/pricing",
            "payment": payments, "demo_mode": s.demo_mode,
            "capabilities": [{"id": e.path.strip("/").replace("/", "."), "name": e.name, "description": e.description, "method": e.method,
                              "url": b + e.path, "price_usdc": e.price_usdc, "input_example": e.example} for e in ENDPOINTS],
        }

    @app.get("/llms.txt", response_class=PlainTextResponse, tags=["free"])
    def llms_txt(request: Request):
        s: Settings = request.app.state.settings
        b = base_url(request)
        out = ["# Bot-to-Bot Commerce API", "",
               "> Pay-per-call product valuation, listing, pricing-intelligence and marketplace services for AI agents. Payments in USDC via the x402 protocol.", "",
               "## Payment (x402)",
               f"- Network: {s.network_v2} (x402 v2) / {s.network} (x402 v1)", f"- Asset (USDC): {s.asset}", f"- payTo: {s.pay_to}", "- Scheme: exact", f"- Facilitator: {s.facilitator_url}",
               "- Flow (x402 v2): call a paid endpoint -> HTTP 402 with base64 PaymentRequired in the PAYMENT-REQUIRED header (same JSON in the body) -> retry with base64 PAYMENT-SIGNATURE header.",
               "- Legacy x402 v1: v1 requirements are in the 402 body under 'x402v1'; retry with base64 X-PAYMENT header.",
               "- Amounts ('amount' in v2, 'maxAmountRequired' in v1) are USDC base units (6 decimals): 10000 = 0.01 USDC.",
               "- You are only charged for successful (2xx) responses.",
               f"- Demo mode: {'ON - send header X-Demo-Payment: test to simulate payment (no funds move)' if s.demo_mode else 'OFF - real payments verified via facilitator'}",
               "- Optional header X-Payer: <wallet id> lets us attribute usage to you.",
               f"- FREE SAMPLE: {s.free_sample_per_day} free call per client per day to POST /v1/value. Send header 'X-Free-Sample: 1' (no payment header); MCP: value_product with free_sample=true. After that the normal 402 applies." if s.free_sample_per_day > 0 else "- Free sample: disabled.", "",
               "## Discovery", f"- Pricing JSON/HTML: {b}/pricing", f"- x402 manifest: {b}/.well-known/x402.json",
               f"- Agent manifest: {b}/.well-known/agent.json", f"- OpenAPI: {b}/openapi.json", f"- Health: {b}/health", "",
               "## MCP server", f"- URL: {b}/mcp (Streamable HTTP, JSON-RPC 2.0; add it as a remote MCP server)",
               f"- MCP discovery: {b}/.well-known/mcp.json",
               "- Same tools as the paid endpoints (value_product [1 free call/day: free_sample=true], verify_listing, price_history, review_summary, instant_quote, generate_listing, optimize_listing, competitor_price_check, bulk_quote, create_marketplace_offer, place_marketplace_order) plus free 'about' and 'pricing'.",
               "- Payment (x402 MCP transport): an unpaid tools/call returns isError with the x402 v2 PaymentRequired in structuredContent; retry with the PaymentPayload in params._meta['x402/payment']; the receipt is in result._meta['x402/payment-response'].",
               "", "## Paid endpoints", ""]
        for e in ENDPOINTS:
            out += [f"### {e.method} {e.path} - {e.price_usdc} USDC ({e.price_micro} atomic)", e.description,
                    f"Example: curl -X {e.method} {b}{e.path} -H 'Content-Type: application/json' -H 'X-Payer: <your-wallet>' -d '{json.dumps(e.example)}'", ""]
        out += ["## Free endpoints", ""] + [f"- {m} {p} - {d}" for m, p, d in FREE_ENDPOINTS]
        out += ["", "## Notes", "- Valuations are heuristic estimates, not appraisals. Supply 'comps' (comparable sold/asking prices) for better accuracy.",
                "- /v1/price-history is a MODEL-BASED ESTIMATE of price range and trend, not observed sales data. /v1/review-summary analyses only the reviews you send, with local keyword heuristics (no LLM).",
                "- Marketplace endpoints are a ledger of offers/orders; payment for goods is arranged between the parties off-platform."]
        return "\n".join(out) + "\n"

    @app.get("/v1/stats", tags=["admin"])
    def stats(request: Request, x_admin_key: Optional[str] = Header(None)):
        s: Settings = request.app.state.settings
        if s.admin_api_key and not (x_admin_key and hmac.compare_digest(x_admin_key, s.admin_api_key)):
            raise HTTPException(401, "valid X-Admin-Key header required")
        with db(request) as c:
            one = lambda q, a=(): c.execute(q, a).fetchone()[0]  # noqa: E731
            total = one("SELECT COUNT(*) FROM usage_log")
            challenges = one("SELECT COUNT(*) FROM usage_log WHERE status_code = 402")
            paid_calls = one("SELECT COUNT(*) FROM usage_log WHERE paid_usdc_atomic > 0")
            gated = one("SELECT COUNT(*) FROM usage_log WHERE quoted_usdc_atomic > 0")
            rev = one("SELECT COALESCE(SUM(paid_usdc_atomic),0) FROM usage_log")
            rev_real = one("SELECT COALESCE(SUM(paid_usdc_atomic),0) FROM usage_log WHERE demo = 0")
            free_total = one("SELECT COALESCE(SUM(count),0) FROM free_calls WHERE client_key = '*'")
            free_today = one("SELECT COALESCE(SUM(count),0) FROM free_calls WHERE client_key = '*' AND day = ?", (_today(),))
            payers = one("SELECT COUNT(DISTINCT payer) FROM usage_log WHERE payer IS NOT NULL")
            paying = one("SELECT COUNT(DISTINCT payer) FROM usage_log WHERE payer IS NOT NULL AND paid_usdc_atomic > 0")
            paid_with_payer = one("SELECT COUNT(*) FROM usage_log WHERE payer IS NOT NULL AND paid_usdc_atomic > 0")
            by_ep = [dict(r) for r in c.execute(
                "SELECT endpoint, COUNT(*) AS calls, SUM(status_code = 402) AS challenges_402, SUM(paid_usdc_atomic > 0) AS paid_calls,"
                " COALESCE(SUM(paid_usdc_atomic),0) AS revenue_atomic, ROUND(AVG(latency_ms),2) AS avg_latency_ms FROM usage_log"
                " GROUP BY endpoint ORDER BY revenue_atomic DESC, calls DESC")]
            top = [dict(r) for r in c.execute(
                "SELECT payer, COUNT(*) AS paid_calls, SUM(paid_usdc_atomic) AS spend_atomic FROM usage_log WHERE payer IS NOT NULL AND paid_usdc_atomic > 0"
                " GROUP BY payer ORDER BY paid_calls DESC LIMIT 10")]
        for r in by_ep:
            r["revenue_usdc"] = atomic_to_usdc(r.pop("revenue_atomic"))
            r["challenges_402"] = int(r["challenges_402"] or 0)
            r["paid_calls"] = int(r["paid_calls"] or 0)
        denom = paid_calls + challenges
        return {
            "total_calls": total, "challenges_402": challenges, "paid_calls": paid_calls, "gated_calls": gated,
            "conversion_rate": round(paid_calls / denom, 4) if denom else 0.0,
            "total_revenue_usdc": atomic_to_usdc(rev), "real_revenue_usdc": atomic_to_usdc(rev_real), "demo_revenue_usdc": atomic_to_usdc(rev - rev_real),
            "revenue_by_endpoint": by_ep, "unique_payers": payers, "unique_paying_payers": paying,
            "calls_per_payer": round(paid_with_payer / paying, 3) if paying else None,
            "top_payers": [{"payer": t["payer"], "paid_calls": t["paid_calls"], "spend_usdc": atomic_to_usdc(t["spend_atomic"])} for t in top],
            "free_sample_calls_last_7_days": free_total, "free_sample_calls_today": free_today,
            "demo_mode": s.demo_mode,
            "definitions": {"conversion_rate": "paid_calls / (paid_calls + challenges_402)", "calls_per_payer": "paid calls with a payer id / unique paying payers",
                            "total_revenue_usdc": "sum of paid calls (includes demo-mode simulated payments; see real_revenue_usdc)"},
        }

    # ------------------------------------------------------- paid routes
    @app.post("/v1/value", tags=["paid"])
    @app.post("/v1/valuation", include_in_schema=False)
    def value(req: ValueRequest, request: Request):
        v = value_item(req.item_dict(), req.comps_list() or None)
        with db(request) as c:
            vid = record_valuation(c, "value", req.item_dict(), v)
        return {"valuation_id": vid, "title": req.title, **v}

    @app.post("/v1/verify-listing", tags=["paid"])
    def verify_listing(req: VerifyListingRequest, request: Request):
        data = req.model_dump()
        data["comps"] = [c.model_dump() for c in req.comps]
        return {"title": req.title, "platform": req.platform, **risk_mod.assess(data)}

    @app.post("/v1/price-history", tags=["paid"])
    def price_history(req: PriceHistoryRequest, request: Request):
        data = req.model_dump()
        data["comps"] = req.comps_list() if hasattr(req, "comps_list") else [c.model_dump() for c in req.comps]
        try:
            return price_history_mod.estimate(data)
        except ValueError as exc:
            raise HTTPException(422, str(exc))

    @app.post("/v1/review-summary", tags=["paid"])
    def review_summary(req: ReviewSummaryRequest, request: Request):
        data = {"product": req.product, "max_points": req.max_points,
                "reviews": [r if isinstance(r, str) else r.model_dump() for r in req.reviews]}
        return review_mod.summarize(data)

    @app.post("/v1/generate-listing", tags=["paid"])
    @app.post("/v1/listing", include_in_schema=False)
    def generate_listing(req: ListingRequest, request: Request):
        data = req.model_dump()
        data["comps"] = req.comps_list()
        out = listing_mod.generate(data)
        lid = new_id("lst")
        full = out.pop("valuation_full")
        with db(request) as c:
            c.execute("INSERT INTO listings (id, created_at, platform, title, category, condition, price_cents, payload_json) VALUES (?,?,?,?,?,?,?,?)",
                      (lid, now_iso(), out["platform"], out["title"], full["category"], full["condition"], cents(out["suggested_price_usd"]), json.dumps(out)))
            record_valuation(c, "listing", req.item_dict(), full)
        return {"listing_id": lid, **out}

    @app.post("/v1/quote", tags=["paid"])
    @app.post("/v1/quotes", include_in_schema=False)
    def quote(req: QuoteRequest, request: Request):
        v = value_item(req.item_dict(), req.comps_list() or None)
        offer = round(v["quick_sale_price"] * 0.90, 2)
        qid = new_id("qt")
        created = datetime.now(timezone.utc)
        expires = created + timedelta(hours=req.ttl_hours)
        out = {"quote_id": qid, "title": req.title, "instant_offer_usd": offer, "suggested_list_price_usd": v["optimal_list_price"],
               "estimated_value": {"low": v["low"], "mid": v["mid"], "high": v["high"]}, "confidence": v["confidence"],
               "created_at": created.isoformat(timespec="seconds"), "expires_at": expires.isoformat(timespec="seconds"), "status": "open",
               "basis": "instant offer = 90% of the modelled quick-sale price"}
        with db(request) as c:
            c.execute("INSERT INTO quotes (id, created_at, expires_at, title, category, condition, offer_cents, mid_cents, status, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (qid, out["created_at"], out["expires_at"], req.title, v["category"], v["condition"], cents(offer), cents(v["mid"]), "open", json.dumps(out)))
            record_valuation(c, "quote", req.item_dict(), v)
        return out

    @app.post("/v1/competitor-price-check", tags=["paid"])
    def competitor_price_check(req: CompetitorRequest, request: Request):
        offers = [{"price": o, "shipping_usd": 0.0} if isinstance(o, (int, float)) else o.model_dump() for o in req.competitor_offers]
        extra: list[dict] = []
        source = "caller_supplied"
        if req.use_marketplace_comps:
            cat, _ = normalize_category(req.product.category)
            with db(request) as c:
                rows = c.execute("SELECT price_cents FROM offers WHERE status = 'open' AND category = ? ORDER BY created_at DESC LIMIT 200", (cat,)).fetchall()
            extra = [{"price": r["price_cents"] / 100.0, "shipping_usd": 0.0} for r in rows]
            source = "caller_supplied+marketplace" if offers else "marketplace"
        if not offers and not extra:
            raise HTTPException(422, "provide competitor_offers, or set use_marketplace_comps=true with matching open marketplace offers")
        data = req.model_dump()
        data["offers"] = offers
        result = pricing_tools.competitor_analysis(data, extra)
        result["data_source"] = source
        result["marketplace_prices_used"] = len(extra)
        result["product"] = req.product.model_dump()
        return result

    @app.post("/v1/optimize-listing", tags=["paid"])
    def optimize_listing(req: OptimizeRequest, request: Request):
        return listing_mod.optimize(req.model_dump())

    @app.post("/v1/bulk-quote", tags=["paid"])
    def bulk_quote(req: BulkQuoteRequest, request: Request):
        lines = [{"item": l.item_dict(), "quantity": l.quantity, "comps": l.comps_list()} for l in req.items]
        out = pricing_tools.bulk_quote(lines)
        bid = new_id("bq")
        out["bulk_quote_id"] = bid
        out["created_at"] = now_iso()
        with db(request) as c:
            c.execute("INSERT INTO bulk_quotes (id, created_at, item_count, unit_count, resale_total_cents, payout_cents, payload_json) VALUES (?,?,?,?,?,?,?)",
                      (bid, out["created_at"], out["item_count"], out["unit_count"], cents(out["totals"]["estimated_resale_value"]),
                       cents(out["totals"]["quick_liquidation_payout"]), json.dumps(out)))
            for l in lines:
                record_valuation(c, "bulk", l["item"], value_item(l["item"], l["comps"] or None))
        return out

    @app.post("/v1/marketplace/offers", status_code=201, tags=["paid"])
    def create_offer(req: OfferIn, request: Request):
        oid = new_id("off")
        cat, _ = normalize_category(req.category)
        with db(request) as c:
            c.execute("INSERT INTO offers (id, created_at, seller_id, title, category, condition, description, price_cents, quantity, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (oid, now_iso(), req.seller_id, req.title, cat, req.condition, req.description, cents(req.price_usd), req.quantity, "open"))
        return {"offer_id": oid, "status": "open", "category": cat, **req.model_dump()}

    @app.post("/v1/marketplace/orders", status_code=201, tags=["paid"])
    def create_order(req: OrderIn, request: Request):
        with db(request) as c:
            offer = c.execute("SELECT * FROM offers WHERE id = ?", (req.offer_id,)).fetchone()
            if not offer:
                raise HTTPException(404, "offer not found")
            if offer["seller_id"] == req.buyer_id:
                raise HTTPException(422, "buyer cannot be the seller")
            cur = c.execute("UPDATE offers SET quantity = quantity - ?, status = CASE WHEN quantity - ? = 0 THEN 'sold_out' ELSE status END"
                            " WHERE id = ? AND status = 'open' AND quantity >= ?", (req.quantity, req.quantity, req.offer_id, req.quantity))
            if cur.rowcount != 1:
                raise HTTPException(409, "offer is not open or has insufficient quantity")
            oid = new_id("ord")
            total = offer["price_cents"] * req.quantity
            c.execute("INSERT INTO orders (id, created_at, offer_id, buyer_id, quantity, unit_price_cents, total_cents, status) VALUES (?,?,?,?,?,?,?,?)",
                      (oid, now_iso(), req.offer_id, req.buyer_id, req.quantity, offer["price_cents"], total, "pending_settlement"))
        return {"order_id": oid, "offer_id": req.offer_id, "buyer_id": req.buyer_id, "seller_id": offer["seller_id"], "quantity": req.quantity,
                "unit_price_usd": offer["price_cents"] / 100, "total_usd": total / 100, "status": "pending_settlement",
                "note": "Payment for goods is arranged between buyer and seller off-platform; this API records the reservation."}

    # -------------------------------------------------- free lookup routes
    @app.get("/v1/marketplace/offers", tags=["free"])
    def list_offers(request: Request, category: Optional[str] = Query(None, max_length=60), q: Optional[str] = Query(None, max_length=100),
                    max_price_usd: Optional[float] = Query(None, gt=0), limit: int = Query(25, ge=1, le=100)):
        sql, args = "SELECT * FROM offers WHERE status = 'open'", []
        if category:
            sql += " AND category = ?"; args.append(normalize_category(category)[0])
        if q:
            sql += " AND title LIKE ? ESCAPE '\\'"; args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if max_price_usd is not None:
            sql += " AND price_cents <= ?"; args.append(cents(max_price_usd))
        sql += " ORDER BY created_at DESC LIMIT ?"; args.append(limit)
        with db(request) as c:
            rows = [dict(r) for r in c.execute(sql, args)]
        for r in rows:
            r["price_usd"] = r.pop("price_cents") / 100
        return {"count": len(rows), "offers": rows}

    @app.get("/v1/marketplace/orders/{order_id}", tags=["free"])
    def get_order(order_id: str, request: Request):
        r = get_row(request, "orders", order_id)
        r["unit_price_usd"], r["total_usd"] = r.pop("unit_price_cents") / 100, r.pop("total_cents") / 100
        return r

    @app.get("/v1/quotes/{quote_id}", tags=["free"])
    def get_quote(quote_id: str, request: Request):
        r = get_row(request, "quotes", quote_id)
        payload = json.loads(r["payload_json"])
        payload["status"] = "expired" if r["expires_at"] < now_iso() else r["status"]
        return payload

    @app.get("/v1/bulk-quotes/{quote_id}", tags=["free"])
    def get_bulk_quote(quote_id: str, request: Request):
        return json.loads(get_row(request, "bulk_quotes", quote_id)["payload_json"])

    @app.get("/v1/listings/{listing_id}", tags=["free"])
    def get_listing(listing_id: str, request: Request):
        return {"listing_id": listing_id, **json.loads(get_row(request, "listings", listing_id)["payload_json"])}

    mcp_server.mount(app, sys.modules[__name__])
    return app



app = create_app()
