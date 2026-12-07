#!/usr/bin/env python3
"""Copywriter for ecom-copy. Standard library only, no network.

Lints product copy for the claims that get stores fined or banned, and for
plain reading (grade level, length). Builds an honest outline of a product
page from store/product.json and store/config.json for Claude to fill in.

    python3 copy_lint.py lint                        # the copy in store/product.json
    python3 copy_lint.py lint --text "Only 3 left! Cures insomnia."
    python3 copy_lint.py lint --file draft.md [--kind ad]
    python3 copy_lint.py outline [--write]           # page skeleton -> product.json "copy"
    python3 copy_lint.py grade --text "..."          # reading grade only
    add --dir DIR (data folder, default store), --json, --today YYYY-MM-DD

Exit code: 0 clean or warnings only, 2 if any ERROR, 1 on bad input.

What it flags (ERROR unless the proof is in product.json, see "evidence")
  scarcity   "only 3 left", "almost sold out", "selling fast", "12 people are
             viewing this": ERROR unless evidence.stock is a real count (and
             "only N left" matches it). FTC staff report "Bringing Dark
             Patterns to Light" (Sept 2022) names False Low Stock, high-demand
             and activity messages: https://www.ftc.gov/reports/bringing-dark-patterns-light
  urgency    "ends tonight", "today only", "last chance", countdowns: ERROR
             unless evidence.sale_ends is a real date today or later. Same
             report: "Baseless Countdown".
  reviews    star ratings, review counts, "customers love", testimonials:
             ERROR unless product.json "reviews" holds real reviews, and any
             number stated matches them. FTC Rule on the Use of Consumer
             Reviews and Testimonials, 16 CFR Part 465 (in force 2024-10-21):
             https://www.ecfr.gov/current/title-16/chapter-I/subchapter-D/part-465
  sold       "212,000+ sold", "10,000 happy customers": ERROR unless
             evidence.units_sold is at least that number (Part 465 and the
             FTC Act: a number you cannot prove is a deceptive claim).
  was price  "was $89", "compare at", "50% off", "save $40", "retail value":
             ERROR unless /ecom-price checked the compare-at and wrote
             compare_at_check.show = true (16 CFR 233.1,
             https://www.law.cornell.edu/cfr/text/16/233.1).
  health     cures, treats, sleep, anxiety, stress relief, mood, therapy,
             "clinically proven", "doctor recommended", "FDA approved"...:
             ERROR. Health claims need "competent and reliable scientific
             evidence": FTC Health Products Compliance Guidance,
             https://www.ftc.gov/business-guidance/resources/health-products-compliance-guidance
             Remove it, or add the study to evidence.claims and have a lawyer
             look at it (the tool then shows it as WARN, not as cleared).
  safety     "non-toxic", "100% safe", "fireproof", "eye-safe", and marks like
             UL, ETL, CE, FCC, RoHS: ERROR unless the mark is in product.json
             "certs" (the certificate you hold from the supplier). Objective
             claims need a reasonable basis before they run: FTC Policy
             Statement Regarding Advertising Substantiation,
             https://www.ftc.gov/legal-library/browse/ftc-policy-statement-regarding-advertising-substantiation
  borrowed   another store's name (from store/teardown/*.json) or "as seen on
             TikTok": ERROR / WARN. Write your own words.
  style      "#1", "best seller", "guaranteed", "viral", 3+ "!": WARN.
reading
  Flesch-Kincaid grade (0.39 x words/sentence + 11.8 x syllables/word -
  15.59), syllables by a vowel-group rule, so treat it as a guide. WARN over
  --max-grade (default 8). Lengths: headline <= 60 characters, 3-6 bullets of
  <= 100 characters, description 40-250 words.

evidence (in store/product.json, all optional)
  "reviews": [{"name", "rating", "text", "date", "verified": true}]
  "evidence": {"stock": 140, "sale_ends": "2026-12-31", "units_sold": 286,
               "claims": {"phrase as written": "source URL or file"}}
  "certs": ["UL", "FCC"]

Not legal advice. The FTC pages above were checked 2026-12-06; rules change
and other countries have their own.
"""

import argparse
import datetime
import glob
import json
import os
import re
import sys

SRC = {
    "dark": "https://www.ftc.gov/reports/bringing-dark-patterns-light",
    "reviews": "https://www.ecfr.gov/current/title-16/chapter-I/subchapter-D/part-465",
    "pricing": "https://www.law.cornell.edu/cfr/text/16/233.1",
    "health": "https://www.ftc.gov/business-guidance/resources/health-products-compliance-guidance",
    "endorse": "https://www.ftc.gov/business-guidance/resources/ftcs-endorsement-guides-what-people-are-asking",
    "proof": "https://www.ftc.gov/legal-library/browse/ftc-policy-statement-regarding-advertising-substantiation",
}
LIMITS = {"max_grade": 8.0, "headline": 60, "bullets_min": 3, "bullets_max": 6, "bullet": 100,
          "desc_min": 40, "desc_max": 250}
N = r"(\d[\d,]*(?:\.\d+)?)"

# (id, category, severity, regex, message, source key)
RULES = [
    ("only-left", "scarcity", "ERROR", r"\bonly\s+" + N + r"\s+(?:left|remaining|in stock)\b",
     "low-stock claim", "dark"),
    ("low-stock", "scarcity", "ERROR",
     r"\b(?:almost|nearly)\s+(?:sold out|gone)\b|\bselling (?:out )?fast\b|\blow stock\b|\blimited stock\b|"
     r"\bgoing fast\b|\bwon'?t last\b|\bbefore (?:it'?s|they'?re) gone\b|\bhigh demand\b",
     "scarcity / demand claim", "dark"),
    ("activity", "scarcity", "ERROR",
     r"\b\d[\d,]*\s+(?:other\s+)?(?:people|shoppers|others)\s+(?:are\s+)?(?:viewing|looking at|watching)\b|"
     r"\bin\s+\d+\s+(?:other\s+)?(?:carts|baskets)\b|\bjust (?:bought|purchased)\b",
     "activity message (people viewing / in carts / just bought)", "dark"),
    ("urgency", "urgency", "ERROR",
     r"\b(?:ends|ending) (?:tonight|today|soon|at midnight|in \d+)\b|\btoday only\b|\blast chance\b|"
     r"\blimited[- ]time\b|\bcountdown\b|\boffer expires\b|\b\d{1,2}:\d{2}:\d{2}\b",
     "deadline / countdown", "dark"),
    ("hurry", "urgency", "WARN", r"\bhurry\b|\bact now\b|\bdon'?t miss out\b|\bfomo\b",
     "pressure wording: fine only if there is a real deadline", "dark"),
    ("stars", "reviews", "ERROR", r"\b([0-5](?:\.\d)?)\s*(?:/\s*5\s*)?(?:stars?|★)|\brated\s+([0-5](?:\.\d)?)\b|"
     r"\b(?:five|5)[- ]star\b", "star rating", "reviews"),
    ("review-count", "reviews", "ERROR", r"\b" + N + r"\+?\s+(?:\w+\s+)?(?:reviews|ratings)\b",
     "review count", "reviews"),
    ("love", "reviews", "ERROR",
     r"\b(?:customers|people|everyone|thousands|buyers|fans)\s+(?:love|rave|swear by|are obsessed|is obsessed)\b|"
     r"\bloved by\b|\bour customers say\b|\btestimonial", "social proof", "reviews"),
    ("sold", "sold", "ERROR",
     r"\b" + N + r"\s*([kKmM])?\+?\s+(?:units\s+)?(?:sold|happy customers|customers|orders)\b",
     "units sold / customer count", "reviews"),
    ("was", "was price", "ERROR",
     r"\bwas\s+\$\s?\d+(?:[,.]\d+)*|\bcompare(?:d)?[- ]at\b|\bregularly\b|\boriginally\b|\b\d{1,2}\s?%\s?off\b|"
     r"\bsave\s+(?:\$\s?\d|\d{1,2}\s?%)|\bretail value\b|\bmsrp\b|\blist price\b|\bfrom\s+\$\d+\s+to\s+\$\d+",
     "former-price / discount claim", "pricing"),
    ("health", "health", "ERROR",
     r"\bcures?\b|\btreats?\b|\btreatment\b|\bheals?\b|\bhealing\b|\bremed(?:y|ies)\b|\binsomnia\b|"
     r"\banxiety\b|\bdepression\b|\bseasonal affective\b|\bsad lamp\b|\bsleep (?:better|faster)\b|"
     r"\bbetter sleep\b|\bfall asleep\b|\bimproves? (?:your )?sleep\b|\bstress[- ]relie(?:f|ving)\b|"
     r"\b(?:relieves?|reduces?|melts? away) (?:stress|anxiety|pain)\b|\bboosts? (?:your )?(?:mood|energy|immun\w*)\b|"
     r"\bmood[- ]boosting\b|\btherap(?:y|eutic)\b|\bclinically (?:proven|tested|shown)\b|"
     r"\bdoctors? recommended\b|\bdermatologist\b|\bfda[- ](?:approved|cleared|registered)\b|\bdetox\b|"
     r"\bpain relief\b|\bweight loss\b|\bburns? fat\b|\banti[- ]aging\b|\bcircadian\b|\bmelatonin\b|"
     r"\bmental health\b|\bwellness benefits?\b|\bscientifically proven\b",
     "health claim", "health"),
    ("safety", "safety", "ERROR",
     r"\bnon[- ]toxic\b|\b100\s?% safe\b|\bcompletely safe\b|\bperfectly safe\b|\bsafe for (?:kids|children|babies)\b|"
     r"\bchild[- ]safe\b|\beye[- ]safe\b|\bfire[- ]?proof\b|\bnever overheats?\b|\bwon'?t overheat\b|"
     r"\bhypoallergenic\b|\bbpa[- ]free\b", "safety claim", "proof"),
    ("cert", "safety", "ERROR", r"\b(UL|ETL|CE|FCC|RoHS|UKCA|CSA)(?:[- ](?:listed|certified|approved|marked))?\b",
     "certification mark", "proof"),
    ("as-seen", "borrowed", "WARN", r"\bas seen on\b|\btiktok made me buy\b|\bviral\b|\bblew up on\b",
     "borrowed fame: only if your own product really was there, and never another store's video", "endorse"),
    ("superlative", "style", "WARN", r"#1\b|\bnumber one\b|\bbest[- ]sell(?:er|ing)\b|\bguaranteed?\b|"
     r"\bbest in the world\b|\bworld'?s (?:best|first)\b|\bunbeatable\b|\bmiracle\b|\blife[- ]changing\b",
     "superlative: needs proof or soften it", "endorse"),
]
COMPILED = [(i, c, sev, re.compile(rx, re.I if i != "cert" else 0), msg, src) for i, c, sev, rx, msg, src in RULES]


class CopyError(Exception):
    pass


# ---------- helpers ----------

def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise CopyError("%s is not valid JSON: %s" % (path, e))


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def to_num(s):
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_date(s, what="date"):
    try:
        return datetime.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise CopyError("%s must be YYYY-MM-DD, got %r" % (what, s))


def copy_fields(copy):
    """Flatten product.json "copy" into [(field, text)]."""
    out = []
    copy = copy or {}
    for k in ("announcement", "headline", "subhead", "description", "cta"):
        if copy.get(k):
            out.append((k, str(copy[k])))
    for i, b in enumerate(copy.get("bullets") or []):
        out.append(("bullets[%d]" % i, str(b)))
    for i, f in enumerate(copy.get("features") or []):
        out.append(("features[%d]" % i, "%s. %s" % (f.get("title", ""), f.get("text", ""))))
    for i, f in enumerate(copy.get("faq") or []):
        out.append(("faq[%d]" % i, "%s %s" % (f.get("q", ""), f.get("a", ""))))
    for i, f in enumerate(copy.get("in_the_box") or []):
        out.append(("in_the_box[%d]" % i, str(f)))
    return out


def teardown_names(data_dir):
    """Other stores' names and domains from store/teardown/*.json (to keep out of your copy)."""
    names = set()
    for path in sorted(glob.glob(os.path.join(data_dir, "teardown", "*.json"))):
        doc = read_json(path, {}) or {}
        if doc.get("store"):
            names.add(str(doc["store"]).strip())
        url = str(doc.get("url") or "")
        m = re.match(r"^(?:https?://)?(?:www\.)?([^/:?#]+)", url)
        if m and "." in m.group(1):
            names.add(m.group(1).lower())
    return sorted(n for n in names if len(n) >= 3)


# ---------- reading ----------

def syllables(word):
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    if len(w) <= 3:
        return 1
    w = re.sub(r"(?:[^laeiouy]es|ed|[^laeiouy]e)$", "", w)
    w = re.sub(r"^y", "", w)
    return max(1, len(re.findall(r"[aeiouy]{1,2}", w)))


def words_of(text):
    return re.findall(r"[A-Za-z][A-Za-z'\-]*|\d[\d,.]*", text)


def grade(text):
    """Flesch-Kincaid grade level, or None for under 10 words."""
    ws = words_of(text)
    if len(ws) < 10:
        return None
    sentences = max(1, len([s for s in re.split(r"[.!?]+(?:\s|$)|\n+", text) if words_of(s)]))
    syl = sum(syllables(w) for w in ws if not w[0].isdigit()) + sum(1 for w in ws if w[0].isdigit())
    return round(0.39 * (len(ws) / float(sentences)) + 11.8 * (syl / float(len(ws))) - 15.59, 1)


# ---------- lint ----------

def _finding(field, rule_id, cat, sev, msg, quote, src, fix=""):
    return {"field": field, "rule": rule_id, "category": cat, "severity": sev, "message": msg,
            "quote": quote, "source": SRC.get(src, src), "fix": fix}


def review_stats(product):
    revs = [r for r in (product.get("reviews") or []) if to_num(r.get("rating")) is not None]
    if not revs:
        return 0, None
    return len(revs), round(sum(to_num(r["rating"]) for r in revs) / len(revs), 1)


def judge(rule_id, m, product, today):
    """None if the evidence in product.json backs the claim, else the fix to show."""
    ev = product.get("evidence") or {}
    if rule_id == "only-left":
        stock = to_num(ev.get("stock"))
        n = to_num(m.group(1))
        if stock is None:
            return "remove it, or put your real stock count in evidence.stock"
        if n != stock:
            return "you have %d in stock (evidence.stock), not %d" % (stock, n)
        return None
    if rule_id in ("low-stock", "activity"):
        return "remove it: only say it if it is true right now, from your real stock or traffic data" \
            if not (ev.get("stock") is not None and rule_id == "low-stock") else \
            "check it is true at your real stock (%s) before it ships" % ev.get("stock")
    if rule_id == "urgency":
        ends = ev.get("sale_ends")
        if ends and parse_date(ends, "evidence.sale_ends") >= today:
            return None
        return "remove it, or set evidence.sale_ends to the real end date (and really end it then)"
    if rule_id in ("stars", "review-count", "love"):
        count, avg = review_stats(product)
        if not count:
            return "remove it: there are no real reviews in product.json yet. Add them as they come in"
        if rule_id == "stars":
            stated = to_num(m.group(1) or m.group(2) or "")
            if stated is not None and abs(stated - avg) > 0.05:
                return "your real average is %.1f from %d review%s" % (avg, count, "" if count == 1 else "s")
            return None
        if rule_id == "review-count":
            stated = to_num(m.group(1))
            if stated is not None and stated > count:
                return "you have %d real review%s, not %s" % (count, "" if count == 1 else "s", m.group(1))
            return None
        return None
    if rule_id == "sold":
        stated = to_num(m.group(1))
        mult = {"k": 1e3, "m": 1e6}.get((m.group(2) or "").lower(), 1)
        real = to_num(ev.get("units_sold"))
        if real is None:
            return "remove it, or put your real total in evidence.units_sold"
        if stated is not None and stated * mult > real:
            return "you have sold %d, not %s" % (real, m.group(0).split()[0])
        return None
    if rule_id == "was":
        chk = product.get("compare_at_check") or {}
        if chk.get("show"):
            return None
        return "remove it, or run /ecom-price (price.py compare) until the compare-at passes"
    if rule_id in ("health", "safety"):
        claims = ev.get("claims") or {}
        if any(m.group(0).lower() in str(k).lower() for k in claims):
            return "evidence noted: have a lawyer check it is 'competent and reliable scientific evidence'"
        if rule_id == "safety":
            return "remove it, or hold the lab test report that proves it and list it in evidence.claims"
        return "remove it: describe what the product does (the light, the size, the parts), not what it does " \
               "to the body"
    if rule_id == "cert":
        certs = [str(c).upper() for c in (product.get("certs") or [])]
        if m.group(1).upper() in certs:
            return None
        return "remove it, or add %s to product.json certs once you hold the certificate" % m.group(1)
    return ""


def lint_text(text, product=None, field="text", today=None, others=()):
    product = product or {}
    today = today or datetime.date.today()
    out = []
    for rid, cat, sev, rx, msg, src in COMPILED:
        for m in rx.finditer(text):
            fix = judge(rid, m, product, today)
            if fix is None:
                continue
            s = sev
            if rid in ("health", "safety") and fix.startswith("evidence noted"):
                s = "WARN"
            if rid == "low-stock" and fix.startswith("check it"):
                s = "WARN"
            out.append(_finding(field, rid, cat, s, msg, m.group(0), src, fix))
    for name in others:
        rx = re.compile(r"(?<![\w.])" + re.escape(name) + r"(?![\w])", re.I)
        m = rx.search(text)
        if m:
            out.append(_finding(field, "other-store", "borrowed", "ERROR",
                                "another store's name (from your teardowns)", m.group(0), "endorse",
                                "remove it: your page never names the store you studied"))
    if text.count("!") >= 3:
        out.append(_finding(field, "shouting", "style", "WARN", "%d exclamation marks" % text.count("!"), "!",
                            "", "one at most"))
    return out


def lint_copy(product, today=None, others=(), max_grade=None):
    copy = product.get("copy") or {}
    fields = copy_fields(copy)
    findings = []
    for field, text in fields:
        findings.extend(lint_text(text, product, field, today, others))
    lim = dict(LIMITS)
    if max_grade is not None:
        lim["max_grade"] = max_grade
    h = copy.get("headline") or ""
    if not h:
        findings.append(_finding("headline", "missing", "length", "WARN", "no headline", "", "", "write one"))
    elif len(h) > lim["headline"]:
        findings.append(_finding("headline", "long", "length", "WARN", "headline is %d characters (max %d)"
                                 % (len(h), lim["headline"]), h, "", "cut it"))
    bullets = copy.get("bullets") or []
    if not (lim["bullets_min"] <= len(bullets) <= lim["bullets_max"]):
        findings.append(_finding("bullets", "count", "length", "WARN", "%d bullets (aim for %d-%d)"
                                 % (len(bullets), lim["bullets_min"], lim["bullets_max"]), "", "", ""))
    for i, b in enumerate(bullets):
        if len(str(b)) > lim["bullet"]:
            findings.append(_finding("bullets[%d]" % i, "long", "length", "WARN",
                                     "bullet is %d characters (max %d)" % (len(str(b)), lim["bullet"]), str(b), "",
                                     "one idea per bullet"))
    desc = copy.get("description") or ""
    nw = len(words_of(desc))
    if desc and not (lim["desc_min"] <= nw <= lim["desc_max"]):
        findings.append(_finding("description", "length", "length", "WARN", "description is %d words (aim for %d-%d)"
                                 % (nw, lim["desc_min"], lim["desc_max"]), "", "", ""))
    body = "\n".join(t for f, t in fields if f not in ("announcement",))
    g = grade(body)
    if g is not None and g > lim["max_grade"]:
        findings.append(_finding("all", "grade", "reading", "WARN", "reading grade %.1f (aim for %s or lower)"
                                 % (g, _n(lim["max_grade"])), "", "", "shorter sentences, shorter words"))
    return {"findings": findings, "grade": g, "words": len(words_of(body)), "fields": len(fields),
            "errors": sum(1 for f in findings if f["severity"] == "ERROR"),
            "warnings": sum(1 for f in findings if f["severity"] == "WARN")}


def _n(x):
    x = float(x)
    return ("%d" % x) if x == int(x) else ("%s" % x)


# ---------- outline ----------

def money(x, cur="USD"):
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$"}.get(cur, cur + " ")
    return sym + "{:,.2f}".format(float(x))


def ship_promise(cfg):
    """Honest delivery line from config.ship: lead days + transit days."""
    sh = (cfg or {}).get("ship") or {}
    lead = int(sh.get("supplier_lead_days", 5))
    lo, hi = [int(x) for x in (sh.get("transit_days") or [7, 12])]
    return {"lead": lead, "transit": [lo, hi], "total": [lead + lo, lead + hi],
            "line": "Ships within %d days. Then %d-%d days in transit." % (lead, lo, hi)}


def outline(product, cfg):
    cfg = cfg or {}
    store = cfg.get("store") or {}
    cur = store.get("currency", "USD")
    sp = ship_promise(cfg)
    returns = int(store.get("returns_days", 30))
    free_over = float(((cfg.get("ship") or {}).get("free_shipping_over")) or 0)
    name = product.get("name") or "your product"
    b = product.get("bundle") or {}
    facts = {
        "price": money(product["price"], cur) if product.get("price") else "(run /ecom-price)",
        "bundle": b.get("label") or ("Buy %s, get %s free" % (b["buy"], b["get"]) if b.get("buy") and b.get("get")
                                     else ""),
        "shipping": sp["line"],
        "returns": "%d-day returns." % returns,
        "free_shipping": ("Free shipping over %s." % money(free_over, cur)) if free_over else "",
    }
    copy = {
        "headline": "TODO: what %s is, in 8 words or fewer (no claims you cannot show)" % name,
        "subhead": "TODO: one sentence: what the buyer sees, holds or gets",
        "bullets": ["TODO: feature -> what it means for the buyer (from your own sample)" for _ in range(4)],
        "description": "TODO: 60-150 words in your own voice. Size, materials, power, what is in the box.",
        "features": [{"title": "TODO", "text": "TODO: a feature you checked on your own sample"} for _ in range(3)],
        "in_the_box": ["1 x %s" % name, "TODO: cable / adapter / manual (check your sample)"],
        "faq": [
            {"q": "How long does shipping take?", "a": "%s Tracking is emailed when it ships." % sp["line"]},
            {"q": "Can I return it?", "a": "Yes. You have %d days from delivery to start a return. See our "
                                           "returns policy." % returns},
            {"q": "How do I pay?", "a": "Checkout is handled by Stripe. We never see your card number."},
            {"q": "TODO: how is it powered? (USB, plug, battery: from your sample)", "a": "TODO"},
            {"q": "TODO: how big is it?", "a": "TODO: measure your sample"},
        ],
        "announcement": " ".join(x for x in (facts["free_shipping"], facts["bundle"]) if x) or "",
    }
    return {"facts": facts, "copy": copy,
            "rules": ["Only facts you can show: your sample, your supplier's spec sheet, your own numbers.",
                      "No reviews, stars or sold counts until they are real.",
                      "No health or safety claims (sleep, mood, anxiety, safe, non-toxic).",
                      "No was price unless /ecom-price passed it.",
                      "Never reuse a sentence from the store you studied."]}


def merge_outline(product, skeleton):
    """Fill only the empty keys of product['copy']; never overwrite what is written."""
    copy = dict(product.get("copy") or {})
    added = []
    for k, v in skeleton.items():
        if not copy.get(k):
            copy[k] = v
            added.append(k)
    return copy, added


# ---------- report ----------

def report(res, label):
    lines = []
    for f in res["findings"]:
        lines.append("%-5s %-14s %-11s %s: \"%s\"" % (f["severity"], f["field"], f["category"], f["message"],
                                                    f["quote"]))
        if f["fix"]:
            lines.append("      fix: " + f["fix"])
        if f["source"]:
            lines.append("      rule: " + f["source"])
    g = "n/a" if res.get("grade") is None else "%.1f" % res["grade"]
    verdict = "FAIL" if res["errors"] else ("PASS with warnings" if res["warnings"] else "PASS")
    lines.append("%s: %s. %d error%s, %d warning%s, %d words, reading grade %s."
                 % (label, verdict, res["errors"], "" if res["errors"] == 1 else "s", res["warnings"],
                    "" if res["warnings"] == 1 else "s", res.get("words", 0), g))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Copywriter: lint product copy, outline a page.")
    ap.add_argument("--dir", default="store")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("lint")
    p.add_argument("--text")
    p.add_argument("--file")
    p.add_argument("--max-grade", type=float)
    p = sub.add_parser("outline")
    p.add_argument("--write", action="store_true")
    p = sub.add_parser("grade")
    p.add_argument("--text")
    p.add_argument("--file")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        today = parse_date(a.today, "--today") if a.today else datetime.date.today()
        product = read_json(os.path.join(a.dir, "product.json"), {}) or {}
        cfg = read_json(os.path.join(a.dir, "config.json"), {}) or {}
        text = getattr(a, "text", None)
        if getattr(a, "file", None):
            with open(a.file, encoding="utf-8") as fh:
                text = fh.read()
        if a.cmd == "grade":
            g = grade(text or "")
            print(json.dumps({"grade": g}) if a.json else ("reading grade %s" % ("n/a (under 10 words)" if g is None
                                                                                  else "%.1f" % g)))
            return 0
        if a.cmd == "lint":
            others = teardown_names(a.dir)
            if text is not None:
                fs = lint_text(text, product, "text", today, others)
                g = grade(text)
                if g is not None and g > (a.max_grade or LIMITS["max_grade"]):
                    fs.append(_finding("text", "grade", "reading", "WARN", "reading grade %.1f" % g, "", "",
                                       "shorter sentences, shorter words"))
                res = {"findings": fs, "grade": g, "words": len(words_of(text)),
                       "errors": sum(1 for f in fs if f["severity"] == "ERROR"),
                       "warnings": sum(1 for f in fs if f["severity"] == "WARN")}
                label = a.file or "text"
            else:
                if not product.get("copy"):
                    raise CopyError("no copy in %s: run outline --write, write it, then lint"
                                    % os.path.join(a.dir, "product.json"))
                res = lint_copy(product, today, others, a.max_grade)
                label = "product.json copy"
            print(json.dumps(res, indent=2, ensure_ascii=False) if a.json else report(res, label))
            return 2 if res["errors"] else 0
        if a.cmd == "outline":
            o = outline(product, cfg)
            if a.write:
                path = os.path.join(a.dir, "product.json")
                if not os.path.exists(path):
                    raise CopyError("no %s: run /ecom-source first" % path)
                product["copy"], added = merge_outline(product, o["copy"])
                write_json(path, product)
            if a.json:
                print(json.dumps(o, indent=2, ensure_ascii=False))
            else:
                print("FACTS (from your files)")
                for k, v in o["facts"].items():
                    if v:
                        print("  %-14s %s" % (k, v))
                print("PAGE")
                for k, v in o["copy"].items():
                    if isinstance(v, list):
                        print("  %s:" % k)
                        for x in v:
                            print("    - %s" % (x if not isinstance(x, dict) else " / ".join(str(y) for y in x.values())))
                    else:
                        print("  %s: %s" % (k, v))
                print("RULES")
                for r in o["rules"]:
                    print("  - " + r)
                if a.write:
                    print("Filled %s in %s (nothing written over)." % (", ".join(added) or "nothing",
                                                                      os.path.join(a.dir, "product.json")))
            return 0
    except CopyError as e:
        print("copy_lint.py: %s" % e, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
