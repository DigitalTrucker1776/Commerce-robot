"""Transparent product valuation engine (pure functions, no I/O).

Every valuation is the product of explicit, itemized factors so a calling agent
(or a human) can see exactly why a number came out the way it did.
These are heuristics + optional caller-supplied comps, NOT an appraisal.
"""
from __future__ import annotations

import math
import statistics
from typing import Any, Optional

ENGINE_VERSION = "2.0.0"

# ---------------------------------------------------------------- conditions
CONDITION_MULT = {
    "new": 1.00,
    "like_new": 0.90,
    "excellent": 0.82,
    "good": 0.70,
    "fair": 0.50,
    "poor": 0.30,
    "for_parts": 0.12,
}
CONDITION_ALIASES = {
    "new_in_box": "new", "sealed": "new", "brand_new": "new", "nib": "new", "new_with_tags": "new", "nwt": "new",
    "mint": "like_new", "open_box": "like_new", "likenew": "like_new", "refurbished": "excellent",
    "very_good": "excellent", "used": "good", "acceptable": "fair", "worn": "poor",
    "broken": "for_parts", "parts": "for_parts", "parts_only": "for_parts", "not_working": "for_parts",
}
CONDITION_LABEL = {
    "new": "New", "like_new": "Like New", "excellent": "Excellent Condition", "good": "Good Condition",
    "fair": "Fair Condition", "poor": "Heavy Wear", "for_parts": "For Parts or Repair",
}


def normalize_condition(value: str) -> str:
    key = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    key = CONDITION_ALIASES.get(key, key)
    if key not in CONDITION_MULT:
        raise ValueError(
            "condition must be one of: " + ", ".join(CONDITION_MULT) + " (aliases such as 'used', 'sealed', 'mint' also work)"
        )
    return key


# ---------------------------------------------------------------- categories
# ref_price: typical NEW retail price of a mainstream item (used only when no original price is given)
# decay: annual exponential decay rate; floor: long-run residual fraction; liquidity: 0-1 speed of sale
CATEGORIES: dict[str, dict[str, Any]] = {
    "electronics": dict(ref_price=250, decay=0.28, floor=0.12, liquidity=0.70, demand="medium", box_weight=1.0),
    "smartphones": dict(ref_price=600, decay=0.45, floor=0.10, liquidity=0.90, demand="high", box_weight=1.0),
    "laptops": dict(ref_price=900, decay=0.35, floor=0.12, liquidity=0.75, demand="medium", box_weight=0.8),
    "tablets": dict(ref_price=400, decay=0.38, floor=0.10, liquidity=0.80, demand="medium", box_weight=1.0),
    "cameras": dict(ref_price=700, decay=0.22, floor=0.15, liquidity=0.55, demand="medium", box_weight=1.2),
    "audio": dict(ref_price=150, decay=0.22, floor=0.12, liquidity=0.65, demand="medium", box_weight=1.0),
    "gaming": dict(ref_price=300, decay=0.20, floor=0.20, liquidity=0.85, demand="high", box_weight=1.5),
    "tv": dict(ref_price=450, decay=0.30, floor=0.10, liquidity=0.40, demand="low", box_weight=0.5),
    "appliances": dict(ref_price=400, decay=0.18, floor=0.12, liquidity=0.35, demand="low", box_weight=0.5),
    "furniture": dict(ref_price=350, decay=0.15, floor=0.10, liquidity=0.30, demand="low", box_weight=0.0),
    "clothing": dict(ref_price=60, decay=0.45, floor=0.05, liquidity=0.55, demand="medium", box_weight=0.3),
    "shoes": dict(ref_price=110, decay=0.35, floor=0.08, liquidity=0.60, demand="medium", box_weight=1.5),
    "handbags": dict(ref_price=500, decay=0.06, floor=0.30, liquidity=0.50, demand="medium", box_weight=1.5),
    "watches": dict(ref_price=600, decay=0.05, floor=0.30, liquidity=0.50, demand="medium", box_weight=2.0),
    "jewelry": dict(ref_price=300, decay=0.03, floor=0.35, liquidity=0.45, demand="medium", box_weight=1.0),
    "books": dict(ref_price=18, decay=0.30, floor=0.08, liquidity=0.50, demand="low", box_weight=0.0),
    "toys": dict(ref_price=35, decay=0.25, floor=0.10, liquidity=0.60, demand="medium", box_weight=2.0),
    "sports": dict(ref_price=150, decay=0.20, floor=0.12, liquidity=0.50, demand="medium", box_weight=0.5),
    "tools": dict(ref_price=160, decay=0.15, floor=0.20, liquidity=0.65, demand="medium", box_weight=0.8),
    "musical_instruments": dict(ref_price=450, decay=0.08, floor=0.30, liquidity=0.50, demand="medium", box_weight=0.5),
    "collectibles": dict(ref_price=80, decay=0.02, floor=0.90, liquidity=0.40, demand="medium", box_weight=2.5),
    "home_garden": dict(ref_price=80, decay=0.20, floor=0.10, liquidity=0.40, demand="low", box_weight=0.3),
    "automotive_parts": dict(ref_price=120, decay=0.12, floor=0.15, liquidity=0.40, demand="low", box_weight=0.3),
    "general": dict(ref_price=100, decay=0.25, floor=0.10, liquidity=0.50, demand="medium", box_weight=1.0),
}
CATEGORY_ALIASES = {
    "phone": "smartphones", "phones": "smartphones", "smartphone": "smartphones", "mobile": "smartphones",
    "laptop": "laptops", "notebook": "laptops", "computer": "laptops", "tablet": "tablets", "ipad": "tablets",
    "camera": "cameras", "headphones": "audio", "speaker": "audio", "speakers": "audio",
    "console": "gaming", "consoles": "gaming", "video_games": "gaming", "games": "gaming",
    "television": "tv", "televisions": "tv", "appliance": "appliances", "kitchen": "appliances",
    "apparel": "clothing", "clothes": "clothing", "shoe": "shoes", "sneakers": "shoes", "footwear": "shoes",
    "bags": "handbags", "bag": "handbags", "handbag": "handbags", "purse": "handbags", "watch": "watches",
    "jewellery": "jewelry", "book": "books", "toy": "toys", "sporting_goods": "sports", "tool": "tools",
    "instruments": "musical_instruments", "instrument": "musical_instruments", "guitar": "musical_instruments",
    "collectible": "collectibles", "antiques": "collectibles", "home": "home_garden", "garden": "home_garden",
    "auto": "automotive_parts", "car_parts": "automotive_parts", "electronic": "electronics",
}


def normalize_category(value: Optional[str]) -> tuple[str, bool]:
    """Return (canonical_category, recognized)."""
    key = str(value or "general").strip().lower().replace("-", "_").replace(" ", "_").replace("&", "and")
    key = CATEGORY_ALIASES.get(key, key)
    if key in CATEGORIES:
        return key, key != "general" or str(value or "general").strip().lower() == "general"
    return "general", False


# --------------------------------------------------------------------- brands
BRAND_TIERS: dict[str, list[str]] = {
    "luxury": ["louis vuitton", "gucci", "chanel", "hermes", "prada", "rolex", "omega", "cartier", "tiffany", "dior",
               "burberry", "balenciaga", "fendi", "tag heuer", "patek philippe", "audemars piguet", "bulgari", "leica",
               "bang & olufsen", "bang and olufsen", "moncler", "saint laurent", "versace", "bottega veneta"],
    "premium": ["apple", "sony", "bose", "samsung", "canon", "nikon", "dyson", "herman miller", "patagonia", "north face",
                "the north face", "nike", "adidas", "lululemon", "levi's", "levis", "coach", "michael kors", "kate spade",
                "fender", "gibson", "yamaha", "dewalt", "milwaukee", "makita", "lego", "nintendo", "playstation",
                "xbox", "microsoft", "garmin", "gopro", "fujifilm", "sennheiser", "kitchenaid", "vitamix", "breville",
                "sonos", "lenovo thinkpad", "thinkpad", "dell xps", "macbook", "bowers & wilkins", "jbl", "arc'teryx",
                "arcteryx", "new balance", "jordan", "omega", "seiko", "tissot", "casio g-shock", "g-shock", "osprey"],
    "mainstream": ["lg", "hp", "dell", "lenovo", "asus", "acer", "panasonic", "philips", "bosch", "black+decker",
                   "black & decker", "ryobi", "hasbro", "mattel", "fisher-price", "under armour", "puma", "reebok",
                   "gap", "old navy", "h&m", "zara", "converse", "vans", "ikea", "cuisinart", "hamilton beach",
                   "ninja", "instant pot", "fitbit", "logitech", "anker", "tp-link", "netgear", "toshiba", "sharp",
                   "skullcandy", "ibanez", "epiphone", "squier", "stanley", "craftsman", "kenmore", "whirlpool"],
    "budget": ["generic", "unbranded", "no brand", "noname", "shein", "temu", "wish", "tomtop", "hyleton"],
}
BRAND_MULT = {"luxury": 1.30, "premium": 1.12, "mainstream": 1.00, "budget": 0.82, "unknown": 0.92}


def classify_brand(brand: Optional[str], tier_override: Optional[str] = None) -> tuple[str, str]:
    """Return (tier, source) where source is 'caller', 'brand_table', 'none' or 'unrecognized'."""
    if tier_override:
        return tier_override, "caller"
    if not brand or not brand.strip():
        return "unknown", "none"
    b = brand.strip().lower()
    for tier, names in BRAND_TIERS.items():
        if b in names:
            return tier, "brand_table"
    for tier, names in BRAND_TIERS.items():
        if any(n in b or b in n for n in names if len(n) >= 4 and len(b) >= 4):
            return tier, "brand_table"
    return "unknown", "unrecognized"


DEMAND_MULT = {"low": 0.90, "medium": 1.00, "high": 1.10}


# --------------------------------------------------------------------- helpers
def r2(x: float) -> float:
    return round(float(x) + 1e-9, 2)


def residual_fraction(age_years: float, decay: float, floor: float) -> float:
    return floor + (1.0 - floor) * math.exp(-decay * max(age_years, 0.0))


def percentile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolated percentile (p in 0..100) of an already sorted list."""
    if not sorted_vals:
        raise ValueError("empty")
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return sorted_vals[int(k)]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def weighted_median(pairs: list[tuple[float, float]]) -> float:
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2.0:
            return v
    return pairs[-1][0]


# ----------------------------------------------------------------------- comps
def process_comps(comps: list[dict], item_condition: str) -> dict[str, Any]:
    """Normalize caller comps: condition-adjust, haircut asking prices, weight by recency, trim outliers."""
    rows = []
    for i, c in enumerate(comps):
        price = float(c["price"])
        adj = price
        notes = []
        cc = c.get("condition")
        if cc:
            try:
                cn = normalize_condition(cc)
                adj *= CONDITION_MULT[item_condition] / CONDITION_MULT[cn]
                notes.append(f"condition-adjusted from {cn} to {item_condition}")
            except ValueError:
                notes.append("unrecognized comp condition ignored")
        weight = 1.0
        if c.get("sold", True):
            notes.append("sold price")
        else:
            adj *= 0.92
            weight *= 0.6
            notes.append("asking price: 8% haircut, weight 0.6")
        if c.get("days_ago") is not None:
            weight *= math.exp(-float(c["days_ago"]) / 120.0)
            notes.append(f"recency weight for {c['days_ago']} days old")
        rows.append({"index": i, "input_price": r2(price), "adjusted_price": r2(adj), "weight": round(weight, 4), "notes": notes})
    kept, dropped = list(rows), []
    if len(rows) >= 4:
        vals = [r["adjusted_price"] for r in rows]
        med = statistics.median(vals)
        mad = statistics.median([abs(v - med) for v in vals])
        for r in rows:
            far = r["adjusted_price"] > 5 * med or r["adjusted_price"] < 0.2 * med
            mad_out = mad > 0 and abs(r["adjusted_price"] - med) > 3.5 * 1.4826 * mad
            if far or mad_out:
                r["notes"].append("discarded as outlier")
                dropped.append(r)
                kept.remove(r)
    value = weighted_median([(r["adjusted_price"], r["weight"]) for r in kept]) if kept else None
    cv = None
    if len(kept) >= 2:
        vals = [r["adjusted_price"] for r in kept]
        mean = statistics.mean(vals)
        cv = statistics.pstdev(vals) / mean if mean else None
    return {"value": value, "used": kept, "discarded": dropped, "cv": cv}


# ---------------------------------------------------------------------- engine
def value_item(item: dict, comps: Optional[list[dict]] = None) -> dict[str, Any]:
    """Value one item. 'item' keys: title, category, brand, brand_tier, condition, age_months,
    original_price_usd, has_original_box, has_accessories, has_manual, is_working, demand."""
    category, recognized = normalize_category(item.get("category"))
    cat = CATEGORIES[category]
    condition = normalize_condition(item.get("condition") or "good")
    tier, tier_src = classify_brand(item.get("brand"), item.get("brand_tier"))
    demand = item.get("demand") or cat["demand"]
    msrp = item.get("original_price_usd")
    age_m = item.get("age_months")
    age_y = (age_m or 0) / 12.0

    factors: list[dict[str, Any]] = []
    assumptions: list[str] = []

    if msrp:
        base, base_note = float(msrp), "Caller-supplied original price used as the starting point."
    else:
        base = float(cat["ref_price"])
        base_note = f"No original price given; using typical new price for '{category}'."
        assumptions.append("No original_price_usd supplied; used the category reference price (less reliable).")
    running = base
    factors.append({"factor": "base_price", "input": r2(base), "multiplier": 1.0, "value_after": r2(running), "explanation": base_note})

    # Age / depreciation
    res = residual_fraction(age_y, cat["decay"], cat["floor"])
    if age_m is None:
        assumptions.append("age_months not supplied; no depreciation applied (value likely overstated for older items).")
        res = 1.0
    running *= res
    factors.append({"factor": "age_depreciation", "input": age_m, "multiplier": round(res, 4), "value_after": r2(running),
                    "explanation": f"Residual = floor + (1-floor)*exp(-decay*years) with decay={cat['decay']}, floor={cat['floor']} for '{category}'."})

    # Brand: full weight when starting from a category reference price, half weight when starting from the real MSRP
    bm = BRAND_MULT[tier]
    bm_eff = 1 + (bm - 1) * (0.5 if msrp else 1.0)
    running *= bm_eff
    factors.append({"factor": "brand_tier", "input": f"{tier} ({tier_src})", "multiplier": round(bm_eff, 4), "value_after": r2(running),
                    "explanation": "Brand strength affects resale retention" + (" (half weight because MSRP already reflects the brand)." if msrp else ".")})

    cm = CONDITION_MULT[condition]
    running *= cm
    factors.append({"factor": "condition", "input": condition, "multiplier": cm, "value_after": r2(running),
                    "explanation": "Standard condition grade multiplier."})

    # Completeness
    bw = cat["box_weight"]
    comp_mult = 1.0 + bw * (0.04 if item.get("has_original_box") else 0.0) + (0.05 if item.get("has_accessories") else 0.0) \
        + bw * (0.01 if item.get("has_manual") else 0.0)
    comp_mult = min(comp_mult, 1.25)
    running *= comp_mult
    factors.append({"factor": "completeness", "input": {"box": bool(item.get("has_original_box")), "accessories": bool(item.get("has_accessories")),
                                                         "manual": bool(item.get("has_manual"))},
                    "multiplier": round(comp_mult, 4), "value_after": r2(running),
                    "explanation": f"Box +{4 * bw:.0f}%, accessories +5%, manual +{bw:.0f}% (box/manual weight {bw} for this category); capped at +25%."})

    working = item.get("is_working", True)
    fm = 1.0 if working else 0.40
    running *= fm
    factors.append({"factor": "functional_status", "input": bool(working), "multiplier": fm, "value_after": r2(running),
                    "explanation": "Non-working items sell at a steep discount to repair/parts buyers." if not working else "Fully working."})

    dm = DEMAND_MULT[demand]
    running *= dm
    factors.append({"factor": "market_demand", "input": demand + ("" if item.get("demand") else " (category default)"), "multiplier": dm,
                    "value_after": r2(running), "explanation": "Demand level scales price; liquidity also drives quick-sale discount and list-price buffer."})

    model_value = max(running, 1.0)

    # Comps blend
    comp_info = None
    mid = model_value
    comp_weight = 0.0
    if comps:
        comp_info = process_comps(comps, condition)
        n = len(comp_info["used"])
        if n:
            comp_weight = min(0.85, 0.25 + 0.12 * n)
            mid = comp_weight * comp_info["value"] + (1 - comp_weight) * model_value
            factors.append({"factor": "comparable_listings", "input": f"{n} used / {len(comp_info['discarded'])} discarded",
                            "multiplier": round(mid / model_value, 4), "value_after": r2(mid),
                            "explanation": f"Weighted-median comp value {r2(comp_info['value'])} blended at weight {comp_weight:.2f} with model value {r2(model_value)}."})
    mid = max(mid, 1.0)

    # Confidence
    conf = 0.35
    if msrp:
        conf += 0.15
    if tier_src in ("caller", "brand_table"):
        conf += 0.10
    if age_m is not None:
        conf += 0.05
    if recognized and category != "general":
        conf += 0.05
    if comp_info and comp_info["used"]:
        conf += min(0.30, 0.07 * len(comp_info["used"]))
        if comp_info["cv"] is not None:
            conf -= min(0.15, comp_info["cv"] * 0.3)
    if not recognized:
        assumptions.append("Category not recognized; treated as 'general' (lower confidence).")
    conf = max(0.05, min(0.95, conf))

    liq = cat["liquidity"] * (1.05 if demand == "high" else 0.95 if demand == "low" else 1.0)
    liq = max(0.05, min(1.0, liq))
    spread = 0.35 - 0.25 * conf
    low, high = mid * (1 - spread), mid * (1 + spread * 1.1)
    quick_disc = 0.30 - 0.15 * liq
    quick = mid * (1 - quick_disc)
    list_markup = 0.05 + 0.12 * (1 - liq) + (0.03 if demand == "high" else 0.0)
    optimal = mid * (1 + list_markup)
    optimal = max(math.floor(optimal) - 0.01, 0.99) if optimal >= 10 else r2(optimal)

    return {
        "engine_version": ENGINE_VERSION,
        "currency": "USD",
        "category": category,
        "condition": condition,
        "brand_tier": tier,
        "low": r2(low), "mid": r2(mid), "high": r2(high),
        "quick_sale_price": r2(quick),
        "optimal_list_price": r2(optimal),
        "confidence": round(conf, 3),
        "liquidity_score": round(liq, 3),
        "model_value": r2(model_value),
        "comps": None if comp_info is None else {
            "used": comp_info["used"], "discarded": comp_info["discarded"],
            "comps_value": None if comp_info["value"] is None else r2(comp_info["value"]), "blend_weight": round(comp_weight, 3)},
        "factors": factors,
        "pricing_notes": {
            "range": f"low/high = mid -{spread*100:.0f}% / +{spread*110:.0f}% (narrower when confidence is higher)",
            "quick_sale": f"mid minus {quick_disc*100:.0f}% (smaller discount for more liquid categories)",
            "optimal_list": f"mid plus {list_markup*100:.0f}% buffer for negotiation/fees, rounded to .99",
        },
        "assumptions": assumptions,
        "disclaimer": "Heuristic estimate for decision support; not an appraisal. Add comps for better accuracy.",
    }
