"""Price-history ESTIMATOR (pure functions, no I/O, no network, no paid models).

Given a product name (or a product URL: only its text is used, the page is never fetched), a condition and optional hints,
it returns an estimated current price range and a month-by-month price trend (past and short forecast) produced by the same
transparent valuation model as /v1/value (category depreciation curves, brand tier, condition, optional caller comps).

THIS IS A MODEL, NOT OBSERVED MARKET DATA: no real sales history is looked up or invented. Every response is labelled as an estimate.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional
from urllib.parse import unquote, urlparse

from valuation import BRAND_TIERS, CATEGORIES, ENGINE_VERSION, classify_brand, normalize_category, r2, value_item

HISTORY_VERSION = "1.0.0"
DEFAULT_AGE_MONTHS = 24.0

# word/phrase -> category (first match wins; order matters: specific before generic)
KEYWORD_CATEGORY: list[tuple[str, str]] = [
    ("iphone", "smartphones"), ("galaxy s", "smartphones"), ("galaxy z", "smartphones"), ("pixel", "smartphones"), ("smartphone", "smartphones"),
    ("phone", "smartphones"), ("macbook", "laptops"), ("thinkpad", "laptops"), ("laptop", "laptops"), ("chromebook", "laptops"), ("notebook", "laptops"),
    ("ipad", "tablets"), ("tablet", "tablets"), ("kindle", "tablets"), ("airpods", "audio"), ("headphones", "audio"), ("earbuds", "audio"),
    ("speaker", "audio"), ("soundbar", "audio"), ("wh-1000", "audio"), ("camera", "cameras"), ("mirrorless", "cameras"), ("dslr", "cameras"),
    ("gopro", "cameras"), ("playstation", "gaming"), ("ps5", "gaming"), ("ps4", "gaming"), ("xbox", "gaming"), ("nintendo", "gaming"),
    ("switch", "gaming"), ("steam deck", "gaming"), ("console", "gaming"), ("television", "tv"), ("oled", "tv"), ("tv", "tv"),
    ("refrigerator", "appliances"), ("washer", "appliances"), ("dryer", "appliances"), ("vacuum", "appliances"), ("blender", "appliances"),
    ("air fryer", "appliances"), ("sofa", "furniture"), ("couch", "furniture"), ("desk", "furniture"), ("chair", "furniture"),
    ("sneakers", "shoes"), ("shoes", "shoes"), ("boots", "shoes"), ("jacket", "clothing"), ("hoodie", "clothing"), ("jeans", "clothing"),
    ("handbag", "handbags"), ("purse", "handbags"), ("watch", "watches"), ("ring", "jewelry"), ("necklace", "jewelry"), ("lego", "toys"),
    ("guitar", "musical_instruments"), ("piano", "musical_instruments"), ("drill", "tools"), ("saw", "tools"), ("bike", "sports"),
    ("trading card", "collectibles"), ("pokemon", "collectibles"), ("vintage", "collectibles"), ("figurine", "collectibles"),
]

_ID_LIKE = re.compile(r"^(?=.*\d)[a-z0-9]{8,}$", re.I)  # e.g. B09V3KXJPB, 1234567890


def name_from_url(url: str) -> tuple[str, str]:
    """Derive (product_name, host) from a product URL using only the text of the URL. Raises ValueError if impossible."""
    p = urlparse(url.strip())
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("product URL must start with http:// or https://")
    host = (p.hostname or "").lower()
    segs = [unquote(s) for s in p.path.split("/") if s]
    cands = []
    for s in segs:
        s2 = re.sub(r"\.(html?|php|aspx?)$", "", s, flags=re.I)
        words = [w for w in re.split(r"[-_+\s]+", s2) if w]
        good = [w for w in words if not _ID_LIKE.match(w)]
        letters = [w for w in good if re.search(r"[A-Za-z]{3,}", w)]
        if len(good) >= 2 and letters:
            cands.append((len(" ".join(good)), " ".join(good)))
    if not cands:
        raise ValueError("could not derive a product name from the URL; pass the product name in 'product' instead")
    return max(cands)[1], host


def detect_category(text: str) -> Optional[str]:
    t = " " + re.sub(r"[^a-z0-9\- ]+", " ", text.lower()) + " "
    for kw, cat in KEYWORD_CATEGORY:
        if re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z])", t):
            return cat
    return None


def detect_brand(text: str) -> Optional[str]:
    t = " " + re.sub(r"[^a-z0-9&'+\- ]+", " ", text.lower()) + " "
    best = None
    for names in BRAND_TIERS.values():
        for n in names:
            if len(n) >= 3 and f" {n} " in t and (best is None or len(n) > len(best)):
                best = n
    return best


def _month_label(today: date, offset: int) -> str:
    idx = today.year * 12 + (today.month - 1) + offset
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def estimate(data: dict, today: Optional[date] = None) -> dict[str, Any]:
    today = today or date.today()
    raw = str(data["product"]).strip()
    assumptions: list[str] = []
    source, host = "name", None
    name = raw
    if re.match(r"^https?:", raw, re.I):
        name, host = name_from_url(raw)
        source = "url"
        assumptions.append("A URL was given: only the product name text in the URL was used; the page was NOT fetched, so its listed price is unknown.")

    cat_src = "caller"
    category = data.get("category")
    if not category or str(category).strip().lower() in ("", "general"):
        detected = detect_category(name)
        if detected:
            category, cat_src = detected, "keywords"
        else:
            category, cat_src = "general", "default"
            assumptions.append("Category could not be detected from the name; used 'general' (lower confidence). Pass 'category' for better results.")
    category, recognized = normalize_category(category)
    if cat_src == "caller" and not recognized:
        assumptions.append("Category not recognized; treated as 'general'.")
    brand = data.get("brand")
    if not brand:
        brand = detect_brand(name)
        if brand:
            assumptions.append(f"Brand '{brand}' detected from the product name.")
    tier, _ = classify_brand(brand, None)

    age = data.get("age_months")
    age_src = "caller"
    if age is None:
        age, age_src = DEFAULT_AGE_MONTHS, "assumed"
        assumptions.append(f"age_months (months since this model was released) not given; assumed {int(DEFAULT_AGE_MONTHS)}. Supply it for a more accurate curve.")
    age = float(age)
    msrp = data.get("original_price_usd")
    if not msrp:
        ref = CATEGORIES[category]["ref_price"]
        assumptions.append(f"No original_price_usd; price LEVEL comes from the typical new price for '{category}' (about USD {ref}), so the shape of the trend is more reliable than the absolute numbers.")
    condition = data.get("condition") or "good"
    comps = data.get("comps") or None

    def item_at(a: float) -> dict:
        return {"title": name, "category": category, "brand": brand, "condition": condition, "age_months": a, "original_price_usd": msrp}

    now_model = value_item(item_at(age), None)
    now_val = value_item(item_at(age), comps) if comps else now_model
    scale = (now_val["mid"] / now_model["mid"]) if comps and now_model["mid"] else 1.0
    if comps:
        assumptions.append(f"{len(comps)} caller comps were blended into today's value and the whole curve was scaled to match it.")

    hist_m = int(data.get("history_months", 12))
    fc_m = int(data.get("forecast_months", 3))

    def point(offset: int) -> Optional[dict]:
        a = age + offset
        if a < 0:
            return None
        v = value_item(item_at(a), None)
        return {"month": _month_label(today, offset), "months_ago": -offset if offset <= 0 else 0, "months_ahead": offset if offset > 0 else 0,
                "low": r2(v["low"] * scale), "mid": r2(v["mid"] * scale), "high": r2(v["high"] * scale)}

    history = [p for o in range(-hist_m, 1) if (p := point(o))]
    forecast = [p for o in range(1, fc_m + 1) if (p := point(o))]
    if len(history) < hist_m + 1:
        assumptions.append(f"History starts at the model's estimated release ({int(age)} months ago); earlier months are omitted.")

    first, last = history[0], history[-1]
    span = len(history) - 1
    if span >= 1 and first["mid"] > 0:
        change_pct = (last["mid"] / first["mid"] - 1) * 100
        monthly = ((last["mid"] / first["mid"]) ** (1 / span) - 1) * 100
    else:
        change_pct = monthly = 0.0
    direction = "falling" if monthly < -0.5 else "rising" if monthly > 0.5 else "stable"
    fc_change = None
    if forecast and last["mid"] > 0:
        fc_change = round((forecast[-1]["mid"] / last["mid"] - 1) * 100, 2)

    conf = now_val["confidence"]
    if age_src == "assumed":
        conf -= 0.05
    if source == "url":
        conf -= 0.05
    conf = round(max(0.05, min(0.9, conf - 0.05)), 3)  # a modelled TREND is less certain than a point valuation

    return {
        "estimate": True,
        "data_source": "heuristic_model",
        "label": "ESTIMATE from a depreciation model. Not observed sales data, not a quote, not an appraisal.",
        "engine_version": ENGINE_VERSION, "price_history_version": HISTORY_VERSION, "currency": "USD", "as_of": today.isoformat(),
        "product": {"name": name, "input_type": source, "url_host": host, "category": category, "category_source": cat_src, "brand": brand,
                    "brand_tier": tier, "condition": now_model["condition"], "age_months": age, "age_source": age_src, "original_price_usd": msrp},
        "estimated_price_range": {"low": r2(now_val["low"]), "mid": r2(now_val["mid"]), "high": r2(now_val["high"]),
                                  "quick_sale": r2(now_val["quick_sale_price"]), "suggested_list_price": r2(now_val["optimal_list_price"])},
        "history": history,
        "forecast": forecast,
        "trend": {"direction": direction, "history_change_pct": round(change_pct, 2), "avg_monthly_change_pct": round(monthly, 2),
                  "annualized_change_pct": round(((1 + monthly / 100) ** 12 - 1) * 100, 2), "forecast_change_pct": fc_change,
                  "months_covered": span,
                  "basis": "Slope of the modelled resale-value curve for this category, brand tier and condition."},
        "confidence": conf,
        "assumptions": assumptions,
        "disclaimer": "Modelled estimate for decision support. No real sales history was retrieved or invented; actual prices vary by model, region and demand. Add comps for a better anchor.",
    }
