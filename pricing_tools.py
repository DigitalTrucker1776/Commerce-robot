"""Competitor price analysis and bulk quoting (pure functions, no I/O)."""
from __future__ import annotations

import statistics
from typing import Any, Optional

from valuation import CONDITION_MULT, percentile, r2, value_item

# platform -> (percent fee, fixed fee USD). APPROXIMATIONS of typical seller fees - verify current rates.
PLATFORM_FEES: dict[str, tuple[float, float]] = {
    "ebay": (0.1325, 0.30),
    "amazon": (0.15, 0.0),
    "shopify": (0.029, 0.30),
    "poshmark": (0.20, 0.0),
    "etsy": (0.095, 0.45),
    "mercari": (0.10, 0.50),
    "facebook": (0.10, 0.0),
    "general": (0.10, 0.30),
}
PLATFORM_ALIASES = {"ebay.com": "ebay", "amazon.com": "amazon", "fba": "amazon", "posh": "poshmark", "fb": "facebook",
                    "facebook_marketplace": "facebook", "marketplace": "facebook", "other": "general", "": "general"}


def normalize_platform(p: Optional[str]) -> str:
    key = str(p or "general").strip().lower().replace(" ", "_")
    key = PLATFORM_ALIASES.get(key, key)
    return key if key in PLATFORM_FEES else "general"


def marketplace_fee(platform: str, gross: float, fee_pct: Optional[float] = None, fee_fixed: Optional[float] = None) -> float:
    pct, fixed = PLATFORM_FEES[normalize_platform(platform)]
    if fee_pct is not None or fee_fixed is not None:
        pct = fee_pct if fee_pct is not None else pct
        fixed = fee_fixed if fee_fixed is not None else fixed
        return gross * pct + fixed
    if normalize_platform(platform) == "poshmark":
        return 2.95 if gross < 15 else gross * 0.20
    return gross * pct + fixed


def _net(price: float, ship_charged: float, ship_cost: float, cost: float, platform: str, fp, ff) -> dict[str, float]:
    gross = price + ship_charged
    fees = marketplace_fee(platform, gross, fp, ff)
    net = gross - fees - ship_cost - cost
    return {"gross_revenue": r2(gross), "marketplace_fees": r2(fees), "net_profit": r2(net),
            "margin_pct": round(100 * net / gross, 2) if gross else 0.0}


def break_even_price(cost: float, ship_charged: float, ship_cost: float, platform: str, min_margin: float, fp, ff) -> Optional[float]:
    """Smallest item price whose net margin (net / gross revenue) >= min_margin, via bisection."""
    def ok(p: float) -> bool:
        gross = p + ship_charged
        return gross > 0 and (gross - marketplace_fee(platform, gross, fp, ff) - ship_cost - cost) / gross >= min_margin

    hi = max(1.0, (cost + ship_cost) * 10 + 100)
    for _ in range(40):
        if ok(hi):
            break
        hi *= 2
    else:
        return None
    lo = 0.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if ok(mid) else (mid, hi)
    return hi


def competitor_analysis(req: dict, extra_prices: Optional[list[dict]] = None) -> dict[str, Any]:
    """req keys: competitor_offers [{price, shipping_usd}], platform, my_price_usd, cost_usd, shipping_cost_usd,
    shipping_charged_usd, min_margin_pct, strategy, fee_pct, fee_fixed_usd, product{}."""
    offers = list(req["offers"]) + list(extra_prices or [])
    totals = sorted(o["price"] + o.get("shipping_usd", 0.0) for o in offers)
    items = sorted(o["price"] for o in offers)
    n = len(totals)
    platform = normalize_platform(req.get("platform"))
    fp, ff = req.get("fee_pct"), req.get("fee_fixed_usd")
    ship_charged = req.get("shipping_charged_usd", 0.0)
    ship_cost = req.get("shipping_cost_usd", 0.0)
    cost = req.get("cost_usd") or 0.0
    min_margin = req.get("min_margin_pct", 10.0) / 100.0

    stats = {
        "count": n, "min": r2(totals[0]), "p25": r2(percentile(totals, 25)), "median": r2(statistics.median(totals)),
        "mean": r2(statistics.mean(totals)), "p75": r2(percentile(totals, 75)), "max": r2(totals[-1]),
        "item_price_median": r2(statistics.median(items)),
        "basis": "delivered price (item price + competitor shipping)",
    }
    if n < 3:
        warn = ["Fewer than 3 competitor prices: percentile/positioning is low-confidence."]
    else:
        warn = []

    position: dict[str, Any] = {}
    my_price = req.get("my_price_usd")
    if my_price is not None:
        mine = my_price + ship_charged
        below = sum(1 for t in totals if t < mine)
        ties = sum(1 for t in totals if abs(t - mine) < 0.005)
        pct = 100.0 * (below + 0.5 * ties) / n
        diff = (mine - stats["median"]) / stats["median"] * 100 if stats["median"] else 0.0
        if diff <= -3:
            label = "undercut" if diff > -20 else "deep_undercut"
        elif diff >= 3:
            label = "premium" if diff < 15 else "significant_premium"
        else:
            label = "parity"
        position = {"my_delivered_price": r2(mine), "market_percentile": round(pct, 1), "vs_median_pct": round(diff, 2), "positioning": label,
                    "net": _net(my_price, ship_charged, ship_cost, cost, platform, fp, ff)}

    strategy = req.get("strategy", "balanced")
    target_delivered = {"fast_sale": stats["p25"] * 0.99, "balanced": stats["median"] * 0.98, "max_margin": stats["p75"]}[strategy]
    target_item = max(target_delivered - ship_charged, 0.01)
    floor = break_even_price(cost, ship_charged, ship_cost, platform, min_margin, fp, ff)
    notes = []
    rec_price = target_item
    if floor is not None and rec_price < floor:
        rec_price = floor
        notes.append(f"Strategy target {r2(target_item)} is below your break-even floor {r2(floor)} (cost, fees, shipping and {req.get('min_margin_pct', 10.0)}% minimum margin); "
                     "price raised to the floor. You cannot compete at this strategy on margin - consider a different supplier cost, platform, or skipping this item.")
    elif floor is None:
        notes.append("Minimum margin is unreachable with these fees; check fee settings.")
    rec_price = round(rec_price + 1e-9, 2)
    scen = []
    for name, d in (("aggressive_p25", stats["p25"]), ("balanced_median", stats["median"] * 0.98), ("premium_p75", stats["p75"])):
        p = max(d - ship_charged, 0.01)
        scen.append({"scenario": name, "item_price": r2(p), **_net(p, ship_charged, ship_cost, cost, platform, fp, ff)})
    rec = {
        "strategy": strategy,
        "recommended_item_price": rec_price,
        "recommended_delivered_price": r2(rec_price + ship_charged),
        "break_even_floor": None if floor is None else r2(floor),
        "net": _net(rec_price, ship_charged, ship_cost, cost, platform, fp, ff),
        "rationale": {
            "fast_sale": "Priced 1% under the 25th percentile to sell quickly.",
            "balanced": "Priced 2% under the market median: competitive without leaving much money on the table.",
            "max_margin": "Priced at the 75th percentile; expect slower sales unless your listing is clearly stronger.",
        }[strategy],
        "notes": notes,
    }
    if cost == 0:
        warn.append("cost_usd not supplied: margins are net of marketplace fees and shipping only.")
    return {
        "platform": platform,
        "fees_are_estimates": True,
        "fee_model": {"percent": fp if fp is not None else PLATFORM_FEES[platform][0], "fixed_usd": ff if ff is not None else PLATFORM_FEES[platform][1],
                      "note": "Platform fee rates are approximations; override with fee_pct / fee_fixed_usd."},
        "market": stats,
        "my_position": position or None,
        "recommendation": rec,
        "scenarios": scen,
        "warnings": warn,
    }


# ------------------------------------------------------------------ bulk quote
VOLUME_TIERS = [  # (min total units, payout rate applied to quick-sale value)
    (50, 0.90), (25, 0.87), (10, 0.85), (5, 0.82), (1, 0.80),
]
SATURATION_STEP, SATURATION_FLOOR = 0.03, 0.80
BUNDLE_MIN_UNITS, BUNDLE_BONUS = 3, 0.015


def volume_rate(total_units: int) -> float:
    for lo, rate in VOLUME_TIERS:
        if total_units >= lo:
            return rate
    return VOLUME_TIERS[-1][1]


def bulk_quote(lines: list[dict]) -> dict[str, Any]:
    """lines: [{item: {...}, quantity: int, comps: [...]}]"""
    total_units = sum(l["quantity"] for l in lines)
    rate = volume_rate(total_units)
    by_cat_units: dict[str, int] = {}
    vals = []
    for l in lines:
        v = value_item(l["item"], l.get("comps") or None)
        vals.append(v)
        by_cat_units[v["category"]] = by_cat_units.get(v["category"], 0) + l["quantity"]
    out_items = []
    tot = {"low": 0.0, "mid": 0.0, "high": 0.0, "quick": 0.0, "payout": 0.0}
    for i, (l, v) in enumerate(zip(lines, vals)):
        q = l["quantity"]
        sat = sum(max(SATURATION_FLOOR, 1 - SATURATION_STEP * k) for k in range(q)) / q
        bundle = BUNDLE_BONUS if by_cat_units[v["category"]] >= BUNDLE_MIN_UNITS else 0.0
        line_low, line_mid, line_high = (v[k] * q * sat for k in ("low", "mid", "high"))
        line_quick = v["quick_sale_price"] * q * sat
        payout = line_quick * (rate + bundle)
        tot["low"] += line_low; tot["mid"] += line_mid; tot["high"] += line_high; tot["quick"] += line_quick; tot["payout"] += payout
        out_items.append({
            "index": i, "title": l["item"]["title"], "category": v["category"], "condition": v["condition"], "quantity": q,
            "unit_mid_value": v["mid"], "unit_quick_sale_price": v["quick_sale_price"], "confidence": v["confidence"],
            "saturation_factor": round(sat, 4), "bundle_bonus": bundle,
            "line_resale_low": r2(line_low), "line_resale_mid": r2(line_mid), "line_resale_high": r2(line_high),
            "line_quick_sale_value": r2(line_quick), "line_liquidation_payout": r2(payout),
        })
    return {
        "currency": "USD", "item_count": len(lines), "unit_count": total_units,
        "volume_tier": {"payout_rate": rate, "tiers": [{"min_units": lo, "payout_rate": r} for lo, r in sorted(VOLUME_TIERS)]},
        "adjustments": {
            "saturation": f"units beyond the first of the same line lose {SATURATION_STEP*100:.0f}% of resale value each (floor {SATURATION_FLOOR*100:.0f}%)",
            "bundle_bonus": f"+{BUNDLE_BONUS*100:.1f}% payout for categories with >= {BUNDLE_MIN_UNITS} units (easier to sell as a lot)",
            "volume_tier": "payout rate applied to quick-sale value rises with total units",
        },
        "totals": {
            "estimated_resale_low": r2(tot["low"]), "estimated_resale_value": r2(tot["mid"]), "estimated_resale_high": r2(tot["high"]),
            "quick_sale_value": r2(tot["quick"]), "quick_liquidation_payout": r2(tot["payout"]),
            "payout_as_pct_of_resale": round(100 * tot["payout"] / tot["mid"], 1) if tot["mid"] else 0.0,
        },
        "items": out_items,
        "disclaimer": "Heuristic estimates; liquidation payout is the modelled amount a bulk buyer might pay, not a guaranteed offer.",
    }
