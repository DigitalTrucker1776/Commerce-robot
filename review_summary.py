"""Review summarizer using LOCAL lexicon heuristics only (no LLM, no network, no paid services).

Input: review texts supplied in the request (optionally with star ratings). Output: sentiment, pros, cons, themes and a short
summary. Sentiment comes from a small English word list with negation/intensifier handling, so it is a rough screen,
not a language-model reading: sarcasm, non-English text and domain slang are mostly missed (low confidence is reported).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

SUMMARY_VERSION = "1.0.0"

POS = {w: 1.0 for w in """great excellent amazing awesome fantastic love loved loves perfect perfectly good nice solid sturdy durable reliable
fast quick smooth easy comfortable comfy beautiful gorgeous sleek stylish worth recommend recommended recommends impressed impressive
superb brilliant outstanding flawless satisfied happy pleased helpful responsive crisp bright clear accurate lightweight quiet
affordable convenient intuitive stable best better wonderful enjoy enjoyed enjoying pleasant premium well-made cozy
generous fresh delicious efficient seamless improved""".split()}
POS.update({w: 0.6 for w in ("decent", "fine", "adequate", "acceptable", "fair", "reasonable", "useful")})
NEG = {w: 1.0 for w in """bad terrible awful horrible poor worst broke broken breaks defective faulty useless disappointing disappointed
disappointment waste junk flimsy cheaply slow laggy buggy glitchy unreliable uncomfortable ugly overpriced expensive noisy loud
loose leaks leaking leaked cracked scratched scratches dead died dies failed fails failure stopped refund hate hated
annoying frustrating frustrated painful difficult confusing complicated fragile smelly stale rude late missing damaged dirty weak
dim blurry inaccurate drains overheats overheating heavy bulky misleading scam fake counterfeit unusable
regret regretted mediocre underwhelming lacking lacks stuck freezes freeze crashes crash""".split()}
NEG.update({w: 0.6 for w in ("meh", "average", "pricey", "small", "tight", "basic")})
NEGATORS = {"not", "no", "never", "cannot", "cant", "dont", "doesnt", "didnt", "isnt", "wasnt", "wont", "hardly", "barely", "without", "nothing"}
INTENS = {"very": 1.4, "really": 1.4, "extremely": 1.6, "super": 1.5, "so": 1.3, "incredibly": 1.6, "absolutely": 1.6, "totally": 1.4,
          "highly": 1.4, "too": 1.3, "completely": 1.5, "truly": 1.4}

# aspect name -> trigger words
ASPECTS: dict[str, tuple[str, ...]] = {
    "battery life": ("battery", "charge", "charging", "charger"),
    "price / value": ("price", "value", "cost", "worth", "money", "pricey", "expensive", "affordable", "overpriced", "cheap"),
    "build quality": ("quality", "build", "built", "material", "materials", "sturdy", "flimsy", "construction", "durable", "durability", "plastic"),
    "shipping & packaging": ("shipping", "shipped", "delivery", "delivered", "arrived", "package", "packaging", "box", "late"),
    "customer service": ("service", "support", "seller", "refund", "warranty", "replacement", "returned"),
    "ease of use": ("easy", "setup", "install", "installation", "intuitive", "instructions", "app", "interface", "use"),
    "performance / speed": ("performance", "speed", "fast", "slow", "lag", "laggy", "powerful", "responsive", "processor"),
    "sound": ("sound", "audio", "bass", "volume", "speaker", "speakers", "noise", "microphone", "mic"),
    "screen / display": ("screen", "display", "brightness", "resolution", "picture", "monitor"),
    "camera": ("camera", "photo", "photos", "video", "lens", "pictures"),
    "comfort & fit": ("comfort", "comfortable", "fit", "fits", "size", "sizing", "tight", "loose", "soft"),
    "design / looks": ("design", "look", "looks", "color", "colour", "style", "sleek", "beautiful", "ugly"),
    "size & weight": ("weight", "heavy", "lightweight", "compact", "bulky", "portable"),
    "reliability": ("broke", "broken", "stopped", "died", "failed", "defective", "reliable", "crash", "crashes", "freezes", "works", "working"),
    "taste / smell": ("taste", "flavor", "flavour", "smell", "scent", "fragrance"),
}

_TOKEN = re.compile(r"[a-z]+(?:[-'][a-z]+)*")


def _tokens(text: str) -> list[str]:
    t = text.lower().replace("’", "'")
    out = []
    for w in _TOKEN.findall(t):
        if w.endswith("n't"):
            out.append("not")  # don't, isn't, ...
        else:
            out.append(w.replace("'", ""))
    return out


def _clauses(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|[\n;]+|\s+(?:but|however|although|though|except)\s+", text.strip(), flags=re.I)
    return [p.strip() for p in parts if p and re.search(r"[A-Za-z]", p)]


def score_clause(text: str) -> tuple[float, int, int, list[tuple[str, float]]]:
    """Return (valence_sum, pos_hits, neg_hits, hits[(word, signed_value)])."""
    toks = _tokens(text)
    total, ph, nh, hits = 0.0, 0, 0, []
    for i, w in enumerate(toks):
        val = POS.get(w, 0.0) - NEG.get(w, 0.0)
        if val == 0.0:
            continue
        mult = 1.0
        negated = False
        for j in range(max(0, i - 3), i):
            if toks[j] in NEGATORS:
                negated = True
            if toks[j] in INTENS:
                mult = max(mult, INTENS[toks[j]])
        if negated:
            val = -val * 0.8
        val *= mult
        total += val
        ph += val > 0
        nh += val < 0
        hits.append((w, val))
    return total, ph, nh, hits


def _label(score: float, pos: int, neg: int) -> str:
    if score >= 0.2:
        return "positive"
    if score <= -0.2:
        return "negative"
    return "mixed" if pos >= 2 and neg >= 2 else "neutral"


def _clip(s: str, n: int = 140) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "..."


def summarize(data: dict) -> dict[str, Any]:
    product = data.get("product")
    max_points = int(data.get("max_points", 5))
    reviews = []
    for r in data["reviews"]:
        if isinstance(r, str):
            reviews.append({"text": r, "rating": None, "title": None})
        else:
            reviews.append({"text": r.get("text") or "", "rating": r.get("rating"), "title": r.get("title")})

    per_review, aspects = [], {}
    word_pos, word_neg = Counter(), Counter()
    seen, dups = set(), 0
    rated = []
    for rv in reviews:
        full = ((rv["title"] + ". ") if rv["title"] else "") + rv["text"]
        key = re.sub(r"\W+", " ", full.lower()).strip() + "|" + str(rv["rating"])
        if key in seen:
            dups += 1
            continue
        seen.add(key)
        tot_p = tot_n = 0
        tot_v = 0.0
        for cl in _clauses(full):
            v, p, n, hits = score_clause(cl)
            tot_v += v
            tot_p += p
            tot_n += n
            for w, val in hits:
                (word_pos if val > 0 else word_neg)[w] += 1
            toks = set(_tokens(cl))
            for asp, trig in ASPECTS.items():
                if toks.intersection(trig):
                    a = aspects.setdefault(asp, {"mentions": 0, "positive": 0, "negative": 0, "pos_ex": None, "neg_ex": None})
                    a["mentions"] += 1
                    if v > 0:
                        a["positive"] += 1
                        a["pos_ex"] = a["pos_ex"] or _clip(cl)
                    elif v < 0:
                        a["negative"] += 1
                        a["neg_ex"] = a["neg_ex"] or _clip(cl)
        text_score = (tot_p - tot_n) / (tot_p + tot_n + 1.0) if (tot_p or tot_n) else 0.0
        if tot_v != 0:
            text_score = math.copysign(abs(text_score), tot_v)
        text_score = max(-1.0, min(1.0, text_score))
        rating = rv["rating"]
        if rating is not None:
            rated.append(float(rating))
            final = 0.6 * ((float(rating) - 3.0) / 2.0) + 0.4 * text_score
        else:
            final = text_score
        per_review.append({"score": final, "pos": tot_p, "neg": tot_n, "has_signal": bool(tot_p or tot_n) or rating is not None})

    n = len(per_review)
    labels = [_label(p["score"], p["pos"], p["neg"]) for p in per_review]
    cnt = Counter(labels)
    pos_n, neg_n = cnt["positive"], cnt["negative"]
    mixed_neutral = n - pos_n - neg_n
    mean = sum(p["score"] for p in per_review) / n if n else 0.0
    tp, tn = sum(p["pos"] for p in per_review), sum(p["neg"] for p in per_review)
    overall = _label(mean, tp, tn)
    signal_share = sum(1 for p in per_review if p["has_signal"]) / n if n else 0.0

    def pick(kind: str) -> list[dict]:
        rows = []
        for asp, a in aspects.items():
            net = a["positive"] - a["negative"]
            if kind == "pro" and a["positive"] >= 1 and net > 0:
                rows.append((net, a["positive"], asp, a, a["pos_ex"]))
            if kind == "con" and a["negative"] >= 1 and net < 0:
                rows.append((-net, a["negative"], asp, a, a["neg_ex"]))
        rows.sort(key=lambda r: (-r[0], -r[1], r[2]))
        return [{"aspect": asp, "mentions": a["mentions"], "positive_mentions": a["positive"], "negative_mentions": a["negative"], "example": ex}
                for _, _, asp, a, ex in rows[:max_points]]

    pros, cons = pick("pro"), pick("con")
    top_pos = [{"term": w, "count": c} for w, c in word_pos.most_common(max_points)]
    top_neg = [{"term": w, "count": c} for w, c in word_neg.most_common(max_points)]
    themes = sorted(aspects.items(), key=lambda kv: (-kv[1]["mentions"], kv[0]))[:max_points]
    avg_rating = round(sum(rated) / len(rated), 2) if rated else None

    notes: list[str] = []
    if n < 5:
        notes.append("Very few reviews: treat the result as anecdotal.")
    if signal_share < 0.5:
        notes.append("Fewer than half the reviews contained recognizable sentiment words (non-English or very short text?); confidence is reduced.")
    if dups:
        notes.append(f"{dups} duplicate review(s) were ignored.")
    conf = max(0.05, min(0.85, (0.15 + 0.06 * n) * (0.4 + 0.6 * signal_share)))

    who = f"for {product} " if product else ""
    pct = lambda k: round(100 * k / n) if n else 0  # noqa: E731
    rating_txt = f"(average rating {avg_rating}/5) " if avg_rating is not None else ""
    parts = [f"Across {n} review{'s' if n != 1 else ''} {who}{rating_txt}"
             f"the overall sentiment reads {overall} ({pct(pos_n)}% positive, {pct(mixed_neutral)}% neutral/mixed, {pct(neg_n)}% negative)."]
    if pros:
        parts.append("Praised: " + ", ".join(p["aspect"] for p in pros[:3]) + ".")
    if cons:
        parts.append("Complaints: " + ", ".join(c["aspect"] for c in cons[:3]) + ".")
    if not pros and not cons:
        parts.append("No clear strengths or weaknesses stood out in the text.")
    parts.append("(Local keyword analysis, not an AI reading.)")

    return {
        "estimate": True,
        "method": "local lexicon heuristics (no LLM, no external calls)",
        "summary_version": SUMMARY_VERSION,
        "product": product,
        "reviews_analyzed": n, "duplicates_ignored": dups,
        "sentiment": {"overall": overall, "score": round(mean, 3), "positive": pos_n, "neutral_or_mixed": mixed_neutral, "negative": neg_n,
                      "positive_pct": pct(pos_n), "negative_pct": pct(neg_n), "average_rating": avg_rating},
        "pros": pros, "cons": cons,
        "top_positive_terms": top_pos, "top_negative_terms": top_neg,
        "themes": [{"aspect": k, "mentions": v["mentions"], "net_sentiment": v["positive"] - v["negative"]} for k, v in themes],
        "summary": " ".join(parts),
        "confidence": round(conf, 3),
        "notes": notes,
        "disclaimer": "Heuristic text analysis of ONLY the reviews you supplied. It can misread sarcasm, slang and non-English text. It does not verify that reviews are genuine.",
    }
