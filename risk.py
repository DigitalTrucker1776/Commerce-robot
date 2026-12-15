"""Listing fraud / scam-risk screening (heuristic) for POST /v1/verify-listing.

Combines independent risk signals (price-vs-market anomaly, red-flag phrases, risky payment methods, off-platform
contact, weak seller history, missing details) into a 0-100 risk score: score = 100 * (1 - prod(1 - w_i)).
Heuristic screening only - not a guarantee that a listing is genuine or fraudulent.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from valuation import value_item

RISK_ENGINE_VERSION = "1.0.0"

# (code, regex, weight, severity, human detail)
PHRASE_RULES: list[tuple[str, str, float, str, str]] = [
    ("off_platform_payment", r"\b(wire transfer|bank transfer|western union|money ?gram|ria transfer)\b", 0.45, "high",
     "Asks for wire/money-transfer payment, which has no buyer protection"),
    ("gift_card_payment", r"\b(gift ?cards?|itunes cards?|steam cards?|google play cards?|amazon cards?)\b", 0.6, "critical",
     "Mentions gift cards as payment, a classic scam pattern"),
    ("crypto_only", r"\b(crypto only|bitcoin only|btc only|usdt only|pay (in|with) (crypto|bitcoin|btc|usdt))\b", 0.35, "high",
     "Insists on irreversible crypto payment for physical goods"),
    ("friends_family", r"\b(friends (and|&) family|f&f|f ?n ?f|gift payment)\b", 0.45, "high",
     "Asks for PayPal friends-and-family style payment that removes buyer protection"),
    ("p2p_app_payment", r"\b(zelle|cash ?app|venmo)\b", 0.2, "medium",
     "Peer-to-peer payment apps offer little or no purchase protection"),
    ("off_platform_contact", r"\b(whats ?app|telegram|signal app|text me|email me|contact me (at|on|via)|dm me on)\b", 0.3, "high",
     "Pushes the conversation off the marketplace"),
    ("pay_outside_platform", r"\b(pay outside|outside (of )?(ebay|amazon|etsy|the (app|site|platform))|avoid (the )?fees|skip (the )?fees)\b", 0.5, "critical",
     "Asks to transact outside the platform"),
    ("deposit_request", r"\b(deposit to hold|holding deposit|send (a )?deposit|reservation fee)\b", 0.35, "high",
     "Requests a deposit before the buyer sees the item"),
    ("shipping_agent", r"\b(shipping agent|courier will collect|delivery agent|customs fee|clearance fee)\b", 0.4, "high",
     "Third-party 'shipping agent' or customs-fee story"),
    ("sob_story", r"\b(deployed|military (base|deployment)|moving (abroad|overseas)|out of (the )?country|divorce sale|deceased)\b", 0.2, "medium",
     "Absent-seller story often used to avoid in-person inspection"),
    ("urgency", r"\b(urgent(ly)?|act fast|first come first served|today only|must go today|quick sale needed)\b", 0.1, "low",
     "High-pressure urgency language"),
    ("counterfeit_terms", r"\b(replica|rep\b|1:1|aaa (quality|grade)|mirror (quality|grade)|inspired by|unbranded copy|super ?fake|dupe)\b", 0.55, "critical",
     "Uses wording that typically signals counterfeit goods"),
    ("box_or_photo_only", r"\b(box only|empty box|photo of|picture of|image of|read description carefully)\b", 0.45, "high",
     "Possible 'box/photo only' listing that looks like the full item"),
    ("locked_device", r"\b(icloud (locked|lock)|activation lock|blacklist(ed)?|bad esn|finance(d)? (locked|owed)|google (frp|lock))\b", 0.35, "high",
     "Device may be locked, blacklisted or still under finance"),
    ("no_returns_no_questions", r"\b(no questions|don'?t ask|no refunds?|sold as is no exceptions)\b", 0.08, "low",
     "Discourages questions or returns"),
]
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(\+?\d[\d\s().-]{8,}\d)(?!\d)")
URL_RE = re.compile(r"\b(https?://|www\.)\S+", re.I)
RISKY_METHODS = {"wire": 0.45, "wire_transfer": 0.45, "western_union": 0.5, "moneygram": 0.5, "gift_card": 0.6, "crypto": 0.3,
                 "zelle": 0.2, "cashapp": 0.2, "cash_app": 0.2, "venmo": 0.15, "paypal_friends_family": 0.45, "check": 0.25,
                 "money_order": 0.3}
SAFE_METHODS = {"platform", "platform_checkout", "escrow", "credit_card", "paypal_goods_services", "cash_on_pickup", "card"}
LUXURY_CATS = {"luxury", "watches", "jewelry", "handbags", "designer", "sneakers", "shoes"}


def _level(score: float) -> str:
    return "low" if score < 25 else "medium" if score < 50 else "high" if score < 75 else "critical"


def assess(req: dict[str, Any]) -> dict[str, Any]:
    signals: list[dict[str, Any]] = []

    def add(code: str, weight: float, severity: str, detail: str, category: str) -> None:
        signals.append({"code": code, "category": category, "severity": severity, "weight": round(weight, 3), "detail": detail})

    title = req.get("title") or ""
    desc = req.get("description") or ""
    text = f"{title}\n{desc}".lower()

    # ---------------------------------------------------------- price anomaly
    price = req.get("price_usd")
    market = req.get("market_price_usd")
    comps = req.get("comps") or []
    source = None
    est = None
    if market:
        est, source = float(market), "caller_market_price"
    elif comps or req.get("original_price_usd"):
        item = {k: req.get(k) for k in ("title", "category", "brand", "condition", "age_months", "original_price_usd")}
        item = {k: v for k, v in item.items() if v is not None}
        v = value_item(item, comps or None)
        est, source = float(v["mid"]), "valuation_model" + ("+comps" if comps else "")
    price_analysis: dict[str, Any] = {"listed_price_usd": price, "estimated_market_usd": round(est, 2) if est else None,
                                      "price_to_market_ratio": None, "source": source}
    if price and est and est > 0:
        ratio = float(price) / est
        price_analysis["price_to_market_ratio"] = round(ratio, 3)
        if ratio < 0.3:
            add("price_far_below_market", 0.6, "critical", f"Listed at {ratio:.0%} of estimated market value", "price")
        elif ratio < 0.5:
            add("price_well_below_market", 0.4, "high", f"Listed at {ratio:.0%} of estimated market value", "price")
        elif ratio < 0.7:
            add("price_below_market", 0.15, "medium", f"Listed at {ratio:.0%} of estimated market value", "price")
        elif ratio > 3.0:
            add("price_far_above_market", 0.15, "medium", f"Listed at {ratio:.1f}x estimated market value (possible bait or laundering)", "price")
    elif price is None:
        add("no_price", 0.1, "low", "No price given", "missing")

    # ------------------------------------------------------------- phrases
    for code, pattern, w, sev, detail in PHRASE_RULES:
        m = re.search(pattern, text, re.I)
        if m:
            add(code, w, sev, f"{detail} (matched '{m.group(0).strip()}')", "language")
    if EMAIL_RE.search(desc) or PHONE_RE.search(desc):
        add("contact_details_in_text", 0.3, "high", "Description contains an email address or phone number", "language")
    if URL_RE.search(desc):
        add("external_link", 0.2, "medium", "Description links to an external site", "language")
    if len(re.findall(r"[A-Z]{4,}", f"{title} {req.get('description') or ''}")) >= 4 or text.count("!") >= 5:
        add("shouting", 0.05, "low", "Excessive caps or exclamation marks", "language")

    # ------------------------------------------------------- payment methods
    for pm in req.get("payment_methods") or []:
        key = re.sub(r"[^a-z_]", "", pm.lower().replace(" ", "_").replace("&", "_").replace("-", "_"))
        if key in RISKY_METHODS:
            add(f"payment_method_{key}", RISKY_METHODS[key], "high" if RISKY_METHODS[key] >= 0.3 else "medium",
                f"Accepts or requires '{pm}', which offers weak buyer protection", "payment")

    # --------------------------------------------------------------- seller
    age = req.get("seller_account_age_days")
    if age is not None:
        if age < 7:
            add("brand_new_seller_account", 0.3, "high", f"Seller account is {age:g} days old", "seller")
        elif age < 30:
            add("new_seller_account", 0.15, "medium", f"Seller account is {age:g} days old", "seller")
    fb = req.get("seller_feedback_count")
    if fb is not None and fb < 3:
        add("little_feedback", 0.15 if fb == 0 else 0.1, "medium", f"Seller has {fb} feedback ratings", "seller")
    rating = req.get("seller_rating_pct")
    if rating is not None and fb and fb >= 3:
        if rating < 90:
            add("poor_seller_rating", 0.35, "high", f"Seller positive rating is {rating:g}%", "seller")
        elif rating < 97:
            add("mixed_seller_rating", 0.1, "low", f"Seller positive rating is {rating:g}%", "seller")
    if req.get("seller_location") and req.get("ships_from") and str(req["seller_location"]).strip().lower() != str(req["ships_from"]).strip().lower():
        add("location_mismatch", 0.2, "medium", f"Seller location '{req['seller_location']}' differs from ships-from '{req['ships_from']}'", "seller")

    # -------------------------------------------------------------- details
    missing: list[str] = []
    photos = req.get("photo_count")
    if photos is not None:
        if photos == 0:
            add("no_photos", 0.3, "high", "Listing has no photos", "missing")
        elif photos == 1:
            add("single_photo", 0.1, "low", "Only one photo", "missing")
    else:
        missing.append("photo_count")
    if req.get("uses_stock_photos"):
        add("stock_photos", 0.2, "medium", "Uses stock/manufacturer photos instead of the actual item", "missing")
    if len(desc.strip()) < 40:
        add("thin_description", 0.12, "low", "Description is missing or very short", "missing")
        missing.append("description")
    cat = (req.get("category") or "general").lower()
    if not req.get("brand") and cat not in ("general", "other"):
        missing.append("brand")
    if cat in LUXURY_CATS and not re.search(r"\b(receipt|serial|certificate|authenticat|proof of purchase|coa)\b", text):
        add("no_authenticity_proof", 0.15, "medium", "High-value branded category with no mention of receipt, serial or authentication", "missing")
    if cat in ("smartphones", "phones", "laptops", "tablets", "electronics") and not re.search(r"\b(imei|serial|model( number)?|battery)\b", text):
        missing.append("model/serial/battery details")
    if price is None:
        missing.append("price_usd")

    # --------------------------------------------------------------- score
    keep = 1.0
    for s in signals:
        keep *= (1.0 - s["weight"])
    score = round(100 * (1 - keep), 1)
    level = _level(score)
    signals.sort(key=lambda s: -s["weight"])
    recs: list[str] = []
    cats = {s["category"] for s in signals}
    if "payment" in cats or any(s["code"] in ("off_platform_payment", "gift_card_payment", "friends_family", "pay_outside_platform", "crypto_only") for s in signals):
        recs.append("Pay only through the marketplace checkout or another method with buyer protection.")
    if any(s["code"] in ("off_platform_contact", "contact_details_in_text", "external_link") for s in signals):
        recs.append("Keep all communication on the platform.")
    if "price" in cats:
        recs.append("Compare against recent sold prices; deals far below market are the most common scam bait.")
    if "seller" in cats:
        recs.append("Check the seller's history and reviews before committing.")
    if any(s["code"] in ("counterfeit_terms", "no_authenticity_proof") for s in signals):
        recs.append("Ask for proof of authenticity (receipt, serial number, third-party authentication).")
    if any(s["code"] in ("no_photos", "single_photo", "stock_photos", "box_or_photo_only") for s in signals):
        recs.append("Request recent photos of the actual item, ideally with a dated note.")
    if not recs:
        recs.append("No strong red flags found; still use platform checkout and inspect on delivery.")
    verdict = {"low": "likely_ok", "medium": "caution", "high": "suspicious", "critical": "likely_scam"}[level]
    return {
        "risk_score": score, "risk_level": level, "verdict": verdict, "signal_count": len(signals), "signals": signals,
        "price_analysis": price_analysis, "missing_details": missing, "recommendations": recs,
        "engine_version": RISK_ENGINE_VERSION,
        "disclaimer": "Heuristic risk screening, not proof of fraud or authenticity. Use it to decide what to check next.",
    }
