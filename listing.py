"""Listing optimization & generation helpers (pure functions, no I/O)."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Optional

from valuation import CONDITION_LABEL, normalize_category, r2, value_item

PLATFORM_RULES = {
    "ebay": {"title_max": 80, "ideal": (55, 80), "desc_words": 60},
    "amazon": {"title_max": 200, "ideal": (80, 150), "desc_words": 50},
    "shopify": {"title_max": 70, "ideal": (40, 70), "desc_words": 80},
    "poshmark": {"title_max": 80, "ideal": (40, 80), "desc_words": 40},
    "etsy": {"title_max": 140, "ideal": (60, 140), "desc_words": 80},
    "general": {"title_max": 80, "ideal": (40, 80), "desc_words": 60},
}
PLATFORM_ALIASES = {"ebay.com": "ebay", "amazon.com": "amazon", "posh": "poshmark", "other": "general", "": "general"}

HYPE = {"amazing", "wow", "look", "l@@k", "must", "awesome", "fantastic", "incredible", "perfect", "cheap", "bargain", "steal",
        "hot", "best", "great", "gorgeous", "stunning", "nr", "wowww", "rare!!!"}
STOP = set("a an and are as at be but by for from has have in is it its of on or our so that the their this to was were will with you your "
           "very just not can new used item items one all any more also than then there these those they them been being into out up".split())
TRUST_WORDS = ["return", "shipping", "ships", "warranty", "authentic", "genuine", "tested", "smoke-free", "smoke free", "pet-free",
               "pet free", "guarantee", "receipt", "as described", "refund"]
UNIT_RE = re.compile(r"\b\d+(\.\d+)?\s?(in|inch|inches|cm|mm|gb|tb|mb|oz|lb|lbs|kg|g|ft|w|v|mah|mp|hz|ghz|x)\b", re.I)
ATTR_WORDS = ["size", "color", "colour", "material", "dimension", "model", "year", "weight", "length", "width", "height", "capacity"]
CATEGORY_KEYWORDS = {
    "electronics": ["tested", "working", "bundle"], "smartphones": ["unlocked", "factory reset", "battery health"],
    "laptops": ["ssd", "ram", "charger included"], "clothing": ["size", "measurements", "fabric"], "shoes": ["size", "soles", "authentic"],
    "handbags": ["authentic", "dust bag", "hardware"], "watches": ["movement", "case size", "box and papers"],
    "collectibles": ["vintage", "rare", "original packaging"], "books": ["edition", "isbn", "paperback"],
    "gaming": ["controller", "tested", "cables included"], "toys": ["complete", "original box", "collectible"],
}


def normalize_platform(p: Optional[str]) -> str:
    key = str(p or "general").strip().lower().replace(" ", "_")
    key = PLATFORM_ALIASES.get(key, key)
    return key if key in PLATFORM_RULES else "general"


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9'+\-./]*", text or "")


def clean_title(title: str) -> str:
    t = re.sub(r"[!*~^|<>_=]+", " ", title or "")
    out, seen = [], set()
    for w in t.split():
        lw = w.lower().strip(".,;:")
        if lw in HYPE or lw in seen:
            continue
        seen.add(lw)
        out.append(w if (w.isupper() and len(w) <= 5) or any(c.isdigit() for c in w) or any(c.isupper() for c in w[1:]) else w[:1].upper() + w[1:])
    return " ".join(out).strip(" -,.")


def build_title(title: str, brand: Optional[str], condition: str, attributes: dict[str, str], limit: int) -> str:
    base = clean_title(title)
    if brand and brand.lower() not in base.lower():
        base = f"{brand.strip()} {base}"
    extras = [str(v) for v in attributes.values() if str(v).strip()]
    extras.append(CONDITION_LABEL[condition] if condition != "new" else "New")
    for e in extras:
        if e.lower() not in base.lower() and len(base) + 3 + len(e) <= limit:
            base = f"{base} - {e}"
    if len(base) > limit:
        base = base[:limit].rsplit(" ", 1)[0].rstrip(" -,")
    return base


def _fragments(description: str) -> list[str]:
    parts = re.split(r"[\n;]|(?<=[.!?])\s+", description or "")
    frags, seen = [], set()
    for p in parts:
        p = re.sub(r"^[\s\-*\u2022]+", "", p).strip(" .!")
        key = p.lower()
        if 8 <= len(p) <= 160 and key not in seen and not (set(_words(key)) & HYPE):
            seen.add(key)
            frags.append(p[:1].upper() + p[1:])
    return frags


def build_description(title: str, brand: Optional[str], condition: str, description: str, attributes: dict[str, str],
                      includes: list[str], features: list[str]) -> str:
    lines = [f"{title}", ""]
    lines.append(f"- Condition: {CONDITION_LABEL[condition]}")
    if brand:
        lines.append(f"- Brand: {brand}")
    for k, v in attributes.items():
        lines.append(f"- {k.replace('_', ' ').title()}: {v}")
    for f in features[:6]:
        lines.append(f"- {f}")
    for f in _fragments(description)[:6]:
        if not any(f.lower() == x.lower() for x in features):
            lines.append(f"- {f}")
    if includes:
        lines.append(f"- Includes: {', '.join(includes)}")
    return "\n".join(lines)


def keywords(title: str, description: str, brand: Optional[str], category: str, condition: str, attributes: dict[str, str], limit: int = 15) -> list[str]:
    c = Counter()
    for w in _words(title):
        c[w.lower()] += 3
    for w in _words(description):
        c[w.lower()] += 1
    for w in _words(" ".join(attributes.values())):
        c[w.lower()] += 2
    if brand:
        c[brand.lower()] += 4
    tags = [w for w, _ in c.most_common() if len(w) >= 3 and w not in STOP and w not in HYPE and not w.isdigit()]
    out = tags[:limit]
    for extra in [category.replace("_", " "), CONDITION_LABEL[condition].lower()] + CATEGORY_KEYWORDS.get(category, []):
        if extra not in out and len(out) < limit:
            out.append(extra)
    return out[:limit]


def score_listing(title: str, description: str, brand: Optional[str], category: str, condition: str, price: Optional[float],
                  platform: str, valuation: dict[str, Any]) -> dict[str, Any]:
    rules = PLATFORM_RULES[platform]
    checks: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []

    def add(name: str, pts: float, mx: float, note: str, sev: str = "", fix: str = "", field: str = ""):
        pts = max(0.0, min(pts, mx))
        checks.append({"check": name, "points": round(pts, 1), "max": mx, "note": note})
        if sev and pts < mx * 0.7:
            issues.append({"severity": sev, "field": field or name, "message": note, "fix": fix})

    tl = len(title or "")
    lo, hi = rules["ideal"]
    if tl == 0:
        add("title_length", 0, 15, "Title is empty.", "high", "Add a descriptive title.", "title")
    elif tl > rules["title_max"]:
        add("title_length", 5, 15, f"Title is {tl} chars; {platform} truncates around {rules['title_max']}.", "high", f"Shorten to <= {rules['title_max']} characters.", "title")
    elif tl < lo:
        add("title_length", 15 * tl / lo, 15, f"Title is short ({tl} chars); aim for {lo}-{hi} to include brand, model and key attributes.", "medium",
            "Add brand, model, size/color and condition.", "title")
    else:
        add("title_length", 15, 15, f"Title length {tl} is in the ideal range.")

    tw = (title or "").lower()
    kp = 0.0
    kn = []
    if brand:
        if brand.lower() in tw:
            kp += 4
        else:
            kn.append("brand missing from title")
    else:
        kp += 2
        kn.append("no brand supplied")
    if any(any(c.isdigit() for c in w) for w in _words(title)):
        kp += 3
    else:
        kn.append("no model/size/number token in title")
    if category.replace("_", " ").split()[0].rstrip("s") in tw or any(k in tw for k in CATEGORY_KEYWORDS.get(category, [])[:0]):
        kp += 3
    else:
        kn.append("category term not in title")
    add("title_keywords", kp, 10, "; ".join(kn) or "Title includes brand, model token and category term.", "medium",
        "Include brand, model number/size, and the product type buyers search for.", "title")

    cond_words = [CONDITION_LABEL[condition].lower().split()[0], condition.replace("_", " ")]
    has_cond = any(w in (title or "").lower() or w in (description or "").lower() for w in cond_words) or "condition" in (description or "").lower()
    add("condition_stated", 5 if has_cond else 0, 5, "Condition stated." if has_cond else "Condition is not stated in title or description.", "medium",
        "State the condition explicitly and describe any flaws.", "description")

    words = len(_words(description))
    need = rules["desc_words"]
    add("description_length", 20 * min(1.0, words / (need * 1.5)), 20,
        f"Description has {words} words; target >= {int(need*1.5)} for {platform}." if words < need * 1.5 else f"Description has {words} words.", "high",
        "Add details: features, dimensions, what is included, flaws, and why it is a good buy.", "description")

    bullets = len(re.findall(r"(?m)^\s*[-*\u2022]\s+\S", description or ""))
    lines_n = len([l for l in (description or "").splitlines() if l.strip()])
    st = (5 if bullets >= 3 else 5 * bullets / 3) + (5 if lines_n >= 4 else 5 * lines_n / 4)
    add("structure", st, 10, f"{bullets} bullets, {lines_n} lines.", "medium", "Use short bullet points and line breaks; buyers skim.", "description")

    dl = (description or "")
    sp = (5 if UNIT_RE.search(dl) else 0) + (5 if any(w in dl.lower() for w in ATTR_WORDS) else 0)
    add("specifics", sp, 10, "Includes measurable specifics." if sp >= 7 else "Few concrete specifics (sizes, capacities, model numbers).", "medium",
        "Add dimensions, capacity, model number, size, color and material.", "description")

    tr = sum(1 for w in TRUST_WORDS if w in dl.lower())
    add("trust_signals", min(10, tr * 2.5), 10, f"{tr} trust signal(s) found." if tr else "No trust signals (returns, shipping, authenticity, testing).", "medium",
        "Mention what you can honestly promise: testing done, return policy, shipping time, authenticity proof, smoke/pet-free home.", "description")

    if price and price > 0:
        if valuation["low"] * 0.85 <= price <= valuation["high"] * 1.15:
            pp, pn = 10, "Price is within the estimated market band."
        else:
            off = (price / valuation["mid"]) if valuation["mid"] else 1
            pp, pn = 3 + 0, f"Price {r2(price)} is {'well above' if off > 1 else 'well below'} the estimated band {valuation['low']}-{valuation['high']}."
        if pp < 10:
            add("pricing", pp, 10, pn, "high", f"Consider pricing near {valuation['optimal_list_price']} (estimated list price).", "price")
        else:
            add("pricing", pp, 10, pn)
    else:
        add("pricing", 0, 10, "No price supplied.", "medium", "Add a price so pricing can be assessed.", "price")

    ttl = title or ""
    tws = ttl.split()
    caps = sum(1 for w in tws if w.isupper() and len(w) > 4)
    hy = 10.0
    hn = []
    if tws and caps / len(tws) > 0.3:
        hy -= 4; hn.append("excessive ALL-CAPS words")
    if re.search(r"[!?]{2,}|[*~^]{2,}", ttl + " " + dl):
        hy -= 3; hn.append("excessive punctuation")
    if set(_words((ttl + " " + dl).lower())) & HYPE:
        hy -= 3; hn.append("hype words")
    lw = [w.lower() for w in tws]
    if len(lw) != len(set(lw)):
        hy -= 2; hn.append("repeated words in title")
    add("hygiene", hy, 10, "; ".join(hn) or "No spam patterns detected.", "medium", "Remove ALL-CAPS shouting, repeated words, hype words and !!! punctuation.", "title")

    total = sum(c["points"] for c in checks)
    grade = "A" if total >= 85 else "B" if total >= 70 else "C" if total >= 55 else "D" if total >= 40 else "F"
    sev = {"high": 0, "medium": 1, "low": 2}
    issues.sort(key=lambda i: sev.get(i["severity"], 3))
    return {"score": int(round(total)), "grade": grade, "breakdown": checks, "issues": issues}


def optimize(req: dict) -> dict[str, Any]:
    platform = normalize_platform(req.get("platform"))
    category, _ = normalize_category(req.get("category"))
    condition = req["condition"]
    brand = req.get("brand")
    attrs = req.get("attributes") or {}
    price = req.get("price_usd")
    val = value_item({"title": req["title"], "category": category, "brand": brand, "condition": condition,
                      "age_months": req.get("age_months"), "original_price_usd": req.get("original_price_usd")}, req.get("comps") or None)
    before = score_listing(req["title"], req.get("description") or "", brand, category, condition, price, platform, val)
    new_title = build_title(req["title"], brand, condition, attrs, PLATFORM_RULES[platform]["title_max"])
    new_desc = build_description(new_title, brand, condition, req.get("description") or "", attrs, req.get("includes") or [], req.get("features") or [])
    tags = keywords(new_title, req.get("description") or "", brand, category, condition, attrs)
    after_price = price if price else val["optimal_list_price"]
    after = score_listing(new_title, new_desc, brand, category, condition, after_price, platform, val)

    pricing_recs = []
    if price:
        if price > val["high"] * 1.15:
            pricing_recs.append(f"Your price {r2(price)} is above the estimated high of {val['high']}; expect slow sales. Consider {val['optimal_list_price']} or add comps to justify it.")
        elif price < val["low"] * 0.85:
            pricing_recs.append(f"Your price {r2(price)} is below the estimated low of {val['low']}; you may be leaving money on the table. Consider {val['optimal_list_price']}.")
        else:
            pricing_recs.append(f"Your price {r2(price)} is within the estimated band {val['low']}-{val['high']}.")
    pricing_recs.append(f"Suggested list price {val['optimal_list_price']} (quick-sale {val['quick_sale_price']}); valuation confidence {val['confidence']} - supply comps for a sharper range.")
    if platform in ("ebay", "poshmark", "mercari"):
        pricing_recs.append("Enable offers/best-offer and price ~8-12% above your floor to leave negotiating room.")
    trust = [
        "Use 6-12 clear photos in natural light, including any flaws, labels/serials, and what is included.",
        "State your return policy and handling time (only promise what you will honor).",
        "Describe testing you actually did (power-on, battery, functions) and any defects honestly.",
        "Mention authenticity proof (receipts, serials, tags) when applicable.",
    ]
    if condition in ("fair", "poor", "for_parts"):
        trust.append("For lower-grade items, list every flaw explicitly with photos to avoid disputes and returns.")
    return {
        "platform": platform,
        "score": before["score"], "grade": before["grade"], "score_breakdown": before["breakdown"], "issues": before["issues"],
        "optimized_title": new_title, "optimized_description": new_desc, "keywords": tags,
        "projected_score": after["score"], "projected_grade": after["grade"],
        "pricing_recommendations": pricing_recs, "trust_recommendations": trust,
        "valuation": {k: val[k] for k in ("low", "mid", "high", "quick_sale_price", "optimal_list_price", "confidence")},
        "note": "The optimized description only restates facts you supplied; add real details (dimensions, defects, included items) and confirm every claim before publishing.",
    }


def generate(req: dict) -> dict[str, Any]:
    """Build a new listing from product facts (no existing copy)."""
    platform = normalize_platform(req.get("platform"))
    category, _ = normalize_category(req.get("category"))
    condition = req["condition"]
    brand = req.get("brand")
    attrs = req.get("attributes") or {}
    val = value_item({"title": req["title"], "category": category, "brand": brand, "brand_tier": req.get("brand_tier"), "condition": condition,
                      "age_months": req.get("age_months"), "original_price_usd": req.get("original_price_usd"),
                      "has_original_box": req.get("has_original_box"), "has_accessories": req.get("has_accessories"),
                      "has_manual": req.get("has_manual"), "is_working": req.get("is_working", True), "demand": req.get("demand")},
                     req.get("comps") or None)
    title = build_title(req["title"], brand, condition, attrs, PLATFORM_RULES[platform]["title_max"])
    includes = list(req.get("includes") or [])
    if req.get("has_original_box"):
        includes.append("original box")
    if req.get("has_accessories"):
        includes.append("accessories")
    if req.get("has_manual"):
        includes.append("manual")
    desc = build_description(title, brand, condition, req.get("description") or "", attrs, includes, req.get("features") or [])
    tags = keywords(title, req.get("description") or "", brand, category, condition, attrs)
    sc = score_listing(title, desc, brand, category, condition, val["optimal_list_price"], platform, val)
    return {"platform": platform, "title": title, "description": desc, "tags": tags, "suggested_price_usd": val["optimal_list_price"],
            "quick_sale_price_usd": val["quick_sale_price"], "valuation": {k: val[k] for k in ("low", "mid", "high", "confidence")},
            "listing_score": sc["score"], "listing_grade": sc["grade"], "valuation_full": val}
