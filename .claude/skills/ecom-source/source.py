#!/usr/bin/env python3
"""Sourcer for ecom-skill: sources the product, compares suppliers, proposes a sample. Standard library only.

    python3 source.py add-quote --product "Sunset Lamp" --supplier "Brightway Lighting Co." --url URL \\
        --unit-cost 6.80 --ship 2.10 --moq 50 --lead-days 5 [--rating 4.9 --orders 2311] \\
        [--cert CE --cert FCC --cert RoHS] [--title "the supplier's listing title"] [--id Q1]
    python3 source.py compare [--price 49]   # landed cost, margin after card fees, ranked
    python3 source.py check [--category electrical] [--market US --market EU]
    python3 source.py pick Q1 [--price 49]   # your supplier: writes product.json (name, brand, cost)
    python3 source.py sample propose --quote Q1 [--qty 1] [--total 8.90]
    python3 source.py sample yes --text "yes, order 1 sample for $8.90"   # the user's words, verbatim
    python3 source.py sample cancel | show

Every command takes --dir (the data folder, default store), --today YYYY-MM-DD and --json.
The names in these usage lines are example data (an invented supplier from the reel's story).

The numbers
  landed      = unit_cost + ship_per_unit (shipping to your customer or your door, per unit)
  card fee    = price x pricing.payment_fee_pct / 100 + pricing.payment_fee_fixed
                (config; default 2.9% + $0.30, Stripe's standard US online card rate,
                https://stripe.com/us/pricing as recorded by ecom-books on 2026-12-06; check current)
  profit/unit = price - landed - card fee
  margin_pct  = profit / price x 100. "meets target" when margin_pct >= pricing.target_margin_pct
                (default 60). max unit cost for the target = price x (1 - target) - fee - ship.
  cash to start = moq x landed (what the first order ties up).
  Duties, VAT, returns, ads and app fees are not in this number: /ecom-price and /ecom-books do those.
  Ranked: quotes with a stop flag last, then margin, then lead time, then rating.

check: what can stop you, before money moves
  STOP  a counterfeit sign in the listing ("replica", "1:1", "dupe", "inspired by", "AAA quality",
        "mirror quality", "high copy" ...), a brand, trademark or licensed character (Disney, Marvel,
        Pokemon, Nike, Stanley, Labubu ...; "for iPhone" style compatibility wording is a CHECK, not a
        stop), the viral store's own name from viral.json or a teardown, or a word on config niche.avoid.
        ecom-source will not propose a sample for a quote with a STOP. Look a name up yourself on
        https://tmsearch.uspto.gov/ (US) or https://www.tmdn.org/tmview/ (EU) when in doubt.
  CHECK safety marks for the category, per market (default US; config store.markets or --market):
    electrical (lamp, LED, USB, charger, projector, plug, speaker ...)
      US  FCC: digital devices and peripherals need authorization (Supplier's Declaration of
              Conformity or certification) before marketing, 47 CFR 15.101,
              https://www.law.cornell.edu/cfr/text/47/15.101. Radios (Bluetooth, Wi-Fi, remotes)
              need an FCC ID.
          UL/ETL: a listing mark from an OSHA-recognized lab (NRTL) for anything that plugs into a
              wall outlet. Ask for it; check what your marketplace and insurer require.
              https://www.osha.gov/nationally-recognized-testing-laboratory-program
      EU  CE + RoHS: the EMC Directive covers electronics,
              https://single-market-economy.ec.europa.eu/sectors/electrical-and-electronic-engineering-industries-eei/electromagnetic-compatibility-emc-directive_en ;
              the Low Voltage Directive covers 50-1000 V AC and 75-1500 V DC,
              https://single-market-economy.ec.europa.eu/sectors/electrical-and-electronic-engineering-industries-eei/low-voltage-directive-lvd_en ;
              CE marking, https://single-market-economy.ec.europa.eu/single-market/ce-marking_en
    battery (lithium, rechargeable, power bank, cordless)
      all UN38.3: lithium cells and batteries must be of a type that passed UN 38.3, and a test
              summary must be available (49 CFR 173.185),
              https://www.phmsa.dot.gov/training/hazmat/new-un-requirement-test-summaries
    children (kids, baby, toy, toddler, infant)
      US  CPC: a Children's Product Certificate based on a CPSC-accepted third-party lab, for
              products designed mainly for children 12 or younger,
              https://www.cpsc.gov/Business--Manufacturing/Testing-Certification/Childrens-Product-Certificate
      EU  CE (toys are among the products that carry it), see the CE page above
    food contact (mug, cup, bottle, tumbler, plate, bowl, kitchen, utensil, cookware)
      US  food-contact: materials that touch food must be allowed by FDA for that use; ask for a
              test report, https://www.fda.gov/food/food-ingredients-packaging/food-ingredient-packaging-terms
      EU  food-contact: Regulation (EC) No 1935/2004,
              https://food.ec.europa.eu/food-safety/chemical-safety/food-contact-materials_en
    every product sold in the EU
      EU  EU-RP: a responsible economic operator in the EU under the General Product Safety
              Regulation (EU) 2023/988, applying since 13 December 2024,
              https://www.gov.uk/government/publications/general-product-safety-regulations-northern-ireland/eu-regulation-2023988-on-general-product-safety-detailed-guidance
  A mark a quote does not list (its --cert values) is flagged "ask for". A listed mark is the
  supplier's claim: ask for the certificate or test report and check it names this product.
  These rules change: check current. This is not legal advice.

sample: a proposal, never an order
  propose  records a proposed sample order (status "proposed") after three checks: no STOP flag
           on the quote, the total is within budget.sample_cap (default 60), and the month's spend
           plus the total fits budget.monthly_cap (ecom-books check_spend, imported from the
           sibling folder; if ecom-books is missing it says "run /ecom-books" and stops).
  yes      records the user's reply word for word with the time. Only a clear yes counts: it starts
           with "yes", has no question mark, no "but", "wait", "if", "maybe", "no" ..., and any
           number in it is the quantity or the total of THIS proposal. Status becomes "approved".
           Claude still never pays: the user places the order on the supplier's site and types
           every card number themselves, then logs it with `books.py add sample`.
  A new proposal clears any earlier yes.

Files: store/suppliers.json {"product", "quotes": [Quote], "picked", "sample", "checks"},
store/product.json (pick writes name, brand, cost; keeps the rest), store/viral.json and
store/teardown/*.json (read for the viral store names), store/config.json, store/ledger.csv.
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import sys
import urllib.parse

DEFAULTS = {
    "store": {"name": "", "markets": ["US"]},
    "niche": {"avoid": []},
    "budget": {"monthly_cap": 500.0, "sample_cap": 60.0},
    "pricing": {"target_margin_pct": 60.0, "payment_fee_pct": 2.9, "payment_fee_fixed": 0.30},
}
CENT = 0.005
YES_WORDS = ("yes", "y", "yep", "yeah")
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later", "hold",
               "unless", "if", "only", "after", "hmm", "nope", "instead"}
BATCH_WORDS = {"all", "every", "everything", "rest"}

COUNTERFEIT = ["replica", "1:1", "dupe", "inspired by", "knockoff", "knock-off", "knock off", "aaa quality",
               "mirror quality", "high copy", "super copy", "unbranded version",
               "original quality", "same as original", "oem logo", "brand logo"]
BRANDS = ["disney", "marvel", "pixar", "star wars", "pokemon", "pokémon", "pikachu", "nintendo", "playstation",
          "xbox", "hello kitty", "sanrio", "barbie", "lego", "harry potter", "minecraft", "fortnite", "nike",
          "adidas", "air jordan", "yeezy", "new balance", "iphone", "airpods", "apple watch", "dyson", "stanley",
          "yeti",
          "owala", "hydro flask", "ugg", "crocs", "lululemon", "gucci", "louis vuitton", "chanel", "dior",
          "prada", "hermes", "hermès", "rolex", "cartier", "labubu", "pop mart", "squishmallow", "nfl", "nba",
          "mlb", "nhl", "fifa", "ferrari", "lamborghini", "tesla", "bmw", "mercedes"]
COMPAT = re.compile(r"\b(?:for|compatible with|fits|works with)\s+(?:the\s+)?([a-z][\w ]{1,20})", re.I)

CATEGORIES = {
    "electrical": ["lamp", "light", "led", "projector", "charger", "usb", "plug", "adapter", "heater", "fan",
                   "electric", "speaker", "bluetooth", "wireless", "power bank", "cable", "neon", "bulb"],
    "battery": ["battery", "rechargeable", "lithium", "li-ion", "power bank", "cordless"],
    "children": ["kid", "kids", "baby", "toy", "toys", "toddler", "infant", "children", "child", "nursery"],
    "food-contact": ["mug", "cup", "bottle", "tumbler", "plate", "bowl", "kitchen", "utensil", "cookware",
                     "lunch box", "waffle", "straw", "cutting board"],
}
SOURCES = {
    "FCC": "https://www.law.cornell.edu/cfr/text/47/15.101",
    "UL/ETL": "https://www.osha.gov/nationally-recognized-testing-laboratory-program",
    "CE": "https://single-market-economy.ec.europa.eu/single-market/ce-marking_en",
    "RoHS": "https://single-market-economy.ec.europa.eu/sectors/electrical-and-electronic-engineering-"
            "industries-eei/electromagnetic-compatibility-emc-directive_en",
    "UN38.3": "https://www.phmsa.dot.gov/training/hazmat/new-un-requirement-test-summaries",
    "CPC": "https://www.cpsc.gov/Business--Manufacturing/Testing-Certification/Childrens-Product-Certificate",
    "food-contact US": "https://www.fda.gov/food/food-ingredients-packaging/food-ingredient-packaging-terms",
    "food-contact EU": "https://food.ec.europa.eu/food-safety/chemical-safety/food-contact-materials_en",
    "EU-RP": "https://www.gov.uk/government/publications/general-product-safety-regulations-northern-ireland/"
             "eu-regulation-2023988-on-general-product-safety-detailed-guidance",
}
# (category, market) -> [(mark, why)]; market "all" applies everywhere
MARKS = {
    ("electrical", "US"): [("FCC", "FCC authorization (SDoC or FCC ID) for the electronics"),
                           ("UL/ETL", "a UL or ETL listing if it plugs into a wall outlet")],
    ("electrical", "EU"): [("CE", "CE marking (EMC; Low Voltage Directive on mains power)"),
                           ("RoHS", "RoHS (restricted substances in electronics)")],
    ("battery", "all"): [("UN38.3", "a UN 38.3 test summary for the lithium battery")],
    ("children", "US"): [("CPC", "a Children's Product Certificate from a CPSC-accepted lab")],
    ("children", "EU"): [("CE", "CE marking for toys")],
    ("food-contact", "US"): [("food-contact", "a food-contact test report (FDA)")],
    ("food-contact", "EU"): [("food-contact", "food-contact compliance (Regulation (EC) No 1935/2004)")],
    ("any", "EU"): [("EU-RP", "a responsible economic operator in the EU (GPSR)")],
}
CERT_ALIASES = {"UL": "UL/ETL", "ETL": "UL/ETL", "UL/ETL": "UL/ETL", "FCC": "FCC", "FCC SDOC": "FCC",
                "FCC ID": "FCC", "CE": "CE", "ROHS": "RoHS", "UN38.3": "UN38.3", "UN 38.3": "UN38.3",
                "MSDS": "MSDS", "CPC": "CPC", "LFGB": "food-contact", "FDA": "food-contact",
                "FOOD-CONTACT": "food-contact", "EU-RP": "EU-RP", "UKCA": "UKCA"}


class SourceError(Exception):
    pass


# ---------------------------------------------------------------- files and config

def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise SourceError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def load_config(data_dir):
    raw = read_json(os.path.join(data_dir, "config.json"), {}) or {}
    cfg = {}
    for sec, vals in DEFAULTS.items():
        cfg[sec] = dict(vals)
        cfg[sec].update(raw.get(sec) or {})
    for sec in raw:
        cfg.setdefault(sec, raw[sec])
    return cfg


def parse_date(value, what="date"):
    try:
        return datetime.datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise SourceError("%s must be YYYY-MM-DD, got %r" % (what, value))


def today_from(value):
    return parse_date(value, "--today") if value else datetime.date.today()


def money(x):
    return "$" + "{:,.2f}".format(float(x))


def is_url(s):
    p = urllib.parse.urlparse(str(s or ""))
    return p.scheme in ("http", "https") and bool(p.netloc)


def load_suppliers(data_dir):
    data = read_json(os.path.join(data_dir, "suppliers.json"), None) or {}
    data.setdefault("product", "")
    data.setdefault("quotes", [])
    data.setdefault("picked", "")
    data.setdefault("sample", {})
    data.setdefault("checks", {})
    return data


def find_quote(data, qid):
    for q in data["quotes"]:
        if q["id"].lower() == str(qid).lower():
            return q
    raise SourceError("no quote %s (quotes: %s)" % (qid, ", ".join(q["id"] for q in data["quotes"]) or "none"))


# ---------------------------------------------------------------- quotes

def norm_cert(c):
    c = str(c).strip()
    return CERT_ALIASES.get(c.upper(), c)


def make_quote(supplier, url, unit_cost, ship, moq, lead_days, rating=None, orders=None, certs=None, title="",
               qid=""):
    if not str(supplier or "").strip():
        raise SourceError("--supplier is required")
    if not is_url(url):
        raise SourceError("--url must be the supplier's listing or quote page (http/https)")
    try:
        unit_cost, ship = float(unit_cost), float(ship)
        moq, lead_days = int(moq), int(lead_days)
    except (TypeError, ValueError):
        raise SourceError("--unit-cost and --ship are numbers, --moq and --lead-days whole numbers")
    if unit_cost <= 0 or ship < 0 or moq < 1 or lead_days < 0:
        raise SourceError("unit cost must be above 0, shipping 0 or more, MOQ at least 1, lead days 0 or more")
    if rating is not None and not 0 <= float(rating) <= 5:
        raise SourceError("--rating is 0 to 5")
    return {"id": qid or "", "supplier": str(supplier).strip(), "url": url, "title": title or "",
            "unit_cost": round(unit_cost, 2), "ship_per_unit": round(ship, 2), "moq": moq,
            "lead_days": lead_days, "rating": float(rating) if rating is not None else None,
            "orders": int(orders) if orders is not None else None,
            "certs": sorted(set(norm_cert(c) for c in (certs or []) if str(c).strip())),
            "landed": round(unit_cost + ship, 2), "margin_pct": None}


def add_quote(data, q, product=""):
    if product:
        if data["product"] and data["product"].lower() != product.lower():
            raise SourceError("suppliers.json is for %r; start a new --dir for %r" % (data["product"], product))
        data["product"] = product
    if not data["product"]:
        raise SourceError("say which product this is for: --product NAME (first quote only)")
    if not q["id"]:
        n = len(data["quotes"]) + 1
        while any(x["id"] == "Q%d" % n for x in data["quotes"]):
            n += 1
        q["id"] = "Q%d" % n
    if any(x["id"].lower() == q["id"].lower() for x in data["quotes"]):
        raise SourceError("quote id %s is taken" % q["id"])
    data["quotes"].append(q)
    return q


def card_fee(price, cfg):
    p = cfg["pricing"]
    return round(float(price) * float(p["payment_fee_pct"]) / 100.0 + float(p["payment_fee_fixed"]), 2)


def economics(q, price, cfg):
    """Pure: one quote at one selling price."""
    fee = card_fee(price, cfg)
    landed = round(q["unit_cost"] + q["ship_per_unit"], 2)
    profit = round(price - landed - fee, 2)
    margin = round(100.0 * profit / price, 1) if price else 0.0
    target = float(cfg["pricing"]["target_margin_pct"])
    max_unit = round(price * (1 - target / 100.0) - fee - q["ship_per_unit"], 2)
    return {"id": q["id"], "supplier": q["supplier"], "landed": landed, "fee": fee,
            "gross_per_unit": round(price - landed, 2), "profit_per_unit": profit, "margin_pct": margin,
            "meets_target": margin + 1e-9 >= target, "max_unit_cost_for_target": max_unit,
            "cash_to_start": round(q["moq"] * landed, 2), "moq": q["moq"], "lead_days": q["lead_days"],
            "rating": q.get("rating"), "orders": q.get("orders")}


def target_price(data_dir, price):
    if price is not None:
        return float(price)
    prod = read_json(os.path.join(data_dir, "product.json"), {}) or {}
    if prod.get("price"):
        return float(prod["price"])
    raise SourceError("no selling price: pass --price, or run /ecom-price first (product.json price)")


def compare(data, price, cfg, flags=None):
    """Writes landed and margin_pct into each quote; returns ranked economics rows."""
    if price <= 0:
        raise SourceError("the selling price must be above 0")
    flags = flags or {}
    rows = []
    for q in data["quotes"]:
        e = economics(q, price, cfg)
        q["landed"], q["margin_pct"] = e["landed"], e["margin_pct"]
        e["stop"] = any(f["level"] == "stop" for f in flags.get(q["id"], []))
        e["asks"] = sum(1 for f in flags.get(q["id"], []) if f["level"] == "check")
        rows.append(e)
    rows.sort(key=lambda e: (e["stop"], -e["margin_pct"], e["lead_days"], -(e["rating"] or 0), e["id"]))
    for i, e in enumerate(rows, 1):
        e["rank"] = i
    return rows


# ---------------------------------------------------------------- checks

def _has(text, word):
    return re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text) is not None


def categories_for(text):
    low = text.lower()
    return [c for c, words in CATEGORIES.items() if any(_has(low, w) for w in words)]


def viral_names(data_dir):
    names = set()
    for c in (read_json(os.path.join(data_dir, "viral.json"), {}) or {}).get("candidates", []):
        if c.get("store"):
            names.add(c["store"])
    folder = os.path.join(data_dir, "teardown")
    if os.path.isdir(folder):
        for f in os.listdir(folder):
            if f.endswith(".json"):
                td = read_json(os.path.join(folder, f), {}) or {}
                if td.get("store"):
                    names.add(td["store"])
    return sorted(n for n in names if len(n) >= 3)


def ip_flags(text, avoid=(), store_names=()):
    """Pure: STOP and CHECK flags for counterfeit signs, trademarks and the avoid list."""
    low = text.lower()
    out = []
    for w in COUNTERFEIT:
        if (_has(low, w) if w[0].isalnum() and w[-1].isalnum() else w in low):
            out.append({"level": "stop", "kind": "counterfeit", "msg": "the listing says \"%s\": a counterfeit "
                                                                      "sign. Do not sell it." % w})
    compat = set()
    for m in COMPAT.finditer(low):
        for b in BRANDS:
            if m.group(1).startswith(b):
                compat.add(b)
    for b in BRANDS:
        if _has(low, b):
            if b in compat:
                out.append({"level": "check", "kind": "trademark",
                            "msg": "\"%s\" appears as compatibility wording. Allowed only to say what it fits; "
                                   "no logos, no implied endorsement." % b})
            else:
                out.append({"level": "stop", "kind": "trademark",
                            "msg": "\"%s\" is a brand, trademark or licensed character. Do not sell it." % b})
    for n in store_names:
        if _has(low, n.lower()):
            out.append({"level": "stop", "kind": "viral-store-name",
                        "msg": "the listing uses \"%s\", the viral store's name. Your store sells under your "
                               "own brand." % n})
    words = set(re.findall(r"[a-z0-9]+", low))
    for a in avoid:
        toks = re.findall(r"[a-z0-9]+", str(a).lower())
        if toks and all(t in words or t.rstrip("s") in words or t + "s" in words for t in toks):
            out.append({"level": "stop", "kind": "avoid", "msg": "\"%s\" is on your avoid list (config niche.avoid)" % a})
    return out


def required_marks(cats, markets):
    out = []
    for m in markets:
        for c in list(cats) + ["any"]:
            for key in ((c, m), (c, "all")):
                for mark, why in MARKS.get(key, []):
                    entry = (mark, m if key[1] != "all" else "all", why, c)
                    if not any(e[0] == mark and e[1] in (entry[1], "all") for e in out):
                        out.append(entry)
    return out


def mark_source(mark, market):
    return SOURCES.get("%s %s" % (mark, market)) or SOURCES.get(mark) or SOURCES.get("%s US" % mark) or ""


def check_quotes(data, cfg, categories=None, markets=None, store_names=()):
    """Pure-ish: flags per quote id plus the categories used. Writes data["checks"]."""
    markets = [m.upper() for m in (markets or cfg["store"].get("markets") or ["US"])]
    base = data.get("product", "")
    cats = list(categories) if categories else categories_for(base + " " + " ".join(q.get("title", "")
                                                                                       for q in data["quotes"]))
    marks = required_marks(cats, markets)
    flags = {}
    for q in data["quotes"]:
        f = ip_flags(" ".join([base, q.get("title", ""), q.get("supplier", "")]),
                     cfg["niche"].get("avoid") or [], store_names)
        have = set(q.get("certs") or [])
        for mark, market, why, cat in marks:
            if mark not in have:
                f.append({"level": "check", "kind": "safety-mark", "mark": mark, "market": market,
                          "msg": "ask %s for %s (%s, %s)" % (q["supplier"].rstrip("."), why,
                                                             "every product" if cat == "any" else cat, market),
                          "source": mark_source(mark, market)})
            else:
                f.append({"level": "info", "kind": "safety-mark", "mark": mark, "market": market,
                          "msg": "%s lists %s: ask for the certificate or test report for this product"
                                 % (q["supplier"].rstrip("."), mark), "source": mark_source(mark, market)})
        flags[q["id"]] = f
    data["checks"] = {"categories": cats, "markets": markets,
                      "marks": [m[0] + " (" + m[1] + ")" for m in marks]}
    return flags, cats, markets


# ---------------------------------------------------------------- pick

def pick(data, data_dir, qid, cfg, price=None):
    q = find_quote(data, qid)
    data["picked"] = q["id"]
    path = os.path.join(data_dir, "product.json")
    prod = read_json(path, None) or {"name": "", "brand": "", "price": None, "compare_at": None, "cost": None,
                                       "bundle": {}, "copy": {}, "images": []}
    brand = cfg["store"].get("name") or prod.get("brand") or ""
    if not prod.get("name"):
        prod["name"] = ("%s %s" % (brand, data["product"])).strip() if brand else data["product"]
    prod["brand"] = brand
    prod["cost"] = round(q["unit_cost"] + q["ship_per_unit"], 2)
    prod["supplier"] = {"quote": q["id"], "name": q["supplier"], "url": q["url"], "lead_days": q["lead_days"]}
    if price is not None:
        prod["price"] = round(float(price), 2)
    for k, v in (("compare_at", None), ("bundle", {}), ("copy", {}), ("images", [])):
        prod.setdefault(k, v)
    write_json(path, prod)
    return q, prod


# ---------------------------------------------------------------- the sample and the yes

def load_books():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ecom-books", "books.py")
    if not os.path.exists(path):
        raise SourceError("ecom-books is missing: run /ecom-books (install the ecom-books folder next to "
                          "ecom-source). No sample is proposed without the budget check.")
    spec = importlib.util.spec_from_file_location("ecom_books_for_source", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "check_spend"):
        raise SourceError("ecom-books has no check_spend: update /ecom-books.")
    return mod


def _num(x):
    try:
        return float(str(x).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


def yes_line(s):
    return "yes, order %d sample%s for %s" % (s["qty"], "" if s["qty"] == 1 else "s", money(s["total"]))


def question(s):
    return "Order a sample: %d x %s from %s, %s total (you place and pay for it on their site). Yes?" % (
        s["qty"], s["product"], s["supplier"], money(s["total"]))


def propose_sample(data, data_dir, qid, qty, total, cfg, today, flags, books=None):
    q = find_quote(data, qid)
    qty = int(qty)
    if qty < 1:
        raise SourceError("--qty is at least 1")
    stops = [f["msg"] for f in flags.get(q["id"], []) if f["level"] == "stop"]
    if stops:
        raise SourceError("no sample for %s: %s" % (q["id"], "; ".join(stops)))
    total = round(float(total), 2) if total is not None else round(qty * (q["unit_cost"] + q["ship_per_unit"]), 2)
    if total <= 0:
        raise SourceError("the sample total must be above 0")
    cap = float(cfg["budget"].get("sample_cap") or DEFAULTS["budget"]["sample_cap"])
    if total > cap + CENT:
        raise SourceError("the sample total %s is over your sample cap %s (config budget.sample_cap)"
                          % (money(total), money(cap)))
    books = books or load_books()
    res = books.check_spend(cfg, os.path.join(data_dir, "ledger.csv"), total, today.isoformat())
    if not res.get("ok"):
        raise SourceError("the budget check blocked it: %s" % "; ".join(res.get("reasons") or ["over the cap"]))
    s = {"quote": q["id"], "supplier": q["supplier"], "url": q["url"], "product": data["product"], "qty": qty,
         "total": total, "status": "proposed", "proposed_at": today.isoformat(),
         "budget": {"sample_cap": cap, "monthly_cap": res.get("cap"),
                    "spent_this_month": res.get("spent_this_month"), "remaining_after": res.get("remaining_after")},
         "yes_text": "", "yes_at": ""}
    s["question"] = question(s)
    s["yes_line"] = yes_line(s)
    data["sample"] = s
    return s


def parse_yes(reply, s):
    """Is this reply a clear yes for THIS sample at THIS total? Returns (ok, why)."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, go, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers this one sample, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    allowed = [float(s["qty"]), float(s["total"])]
    for n in re.findall(r"\d[\d,]*(?:\.\d+)?", raw):
        v = _num(n)
        if v is None or not any(abs(v - a) < CENT for a in allowed):
            return False, "the reply says %s, but this sample is %d for %s" % (n, s["qty"], money(s["total"]))
    return True, "a clear yes for %d x %s from %s, %s" % (s["qty"], s["product"], s["supplier"], money(s["total"]))


def record_yes(data, text, now):
    s = data.get("sample") or {}
    if s.get("status") != "proposed":
        raise SourceError("there is no proposed sample waiting for a yes (status: %s)" % (s.get("status") or "none"))
    ok, why = parse_yes(text, s)
    if not ok:
        raise SourceError("not recorded: %s. Ask: %s" % (why, s["question"]))
    s["yes_text"] = text
    s["yes_at"] = now
    s["status"] = "approved"
    return s, why


# ---------------------------------------------------------------- output

def render_compare(rows, price, cfg, product):
    t = float(cfg["pricing"]["target_margin_pct"])
    lines = ["%s at %s (card fee %s%% + %s; target margin %g%%)" % (
        product, money(price), "%g" % float(cfg["pricing"]["payment_fee_pct"]),
        money(cfg["pricing"]["payment_fee_fixed"]), t), ""]
    lines.append("  %2s  %-4s  %-26s %7s %7s %8s %7s %5s %4s %6s %9s" % (
        "#", "id", "supplier", "landed", "fee", "profit", "margin", "lead", "moq", "rating", "to start"))
    for e in rows:
        lines.append("  %2d  %-4s  %-26s %7s %7s %8s %6.1f%% %4dd %4d %6s %9s%s" % (
            e["rank"], e["id"], e["supplier"][:26], money(e["landed"]), money(e["fee"]),
            money(e["profit_per_unit"]), e["margin_pct"], e["lead_days"], e["moq"],
            "%.1f" % e["rating"] if e["rating"] is not None else "?", money(e["cash_to_start"]),
            "  STOP" if e["stop"] else ""))
    if rows:
        b = rows[0]
        lines += ["", "  Best: %s %s: %s landed, %s per unit before the card fee, %s after it (%.1f%%), %s." % (
            b["id"], b["supplier"].rstrip("."), money(b["landed"]), money(b["gross_per_unit"]), money(b["profit_per_unit"]),
            b["margin_pct"], "meets the target" if b["meets_target"] else "below the target"),
            "  For a %g%% margin the unit cost must stay under %s." % (t, money(b["max_unit_cost_for_target"]))]
    else:
        lines.append("  no quotes yet: `source.py add-quote` (see SKILL.md)")
    lines += ["", "  Not in these numbers: duties, VAT, returns, ads, apps. Not financial advice."]
    return "\n".join(lines) + "\n"


def render_check(data, flags, cats, markets):
    lines = ["%s  categories: %s  markets: %s" % (data["product"], ", ".join(cats) or "none found",
                                                  ", ".join(markets)), ""]
    for q in data["quotes"]:
        fl = flags.get(q["id"], [])
        stop = [f for f in fl if f["level"] == "stop"]
        lines.append("  %s %s  %s" % (q["id"], q["supplier"], "STOP" if stop else "ok to sample, after the asks"
                                       if any(f["level"] == "check" for f in fl) else "ok"))
        for f in fl:
            lines.append("    %-5s %s%s" % (f["level"].upper(), f["msg"], "  " + f["source"] if f.get("source") else ""))
    lines += ["", "  Marks a supplier lists are claims: get the certificate or test report for this exact product.",
              "  Rules change: check current. Not legal advice."]
    return "\n".join(lines) + "\n"


def render_sample(s):
    if not s:
        return "no sample proposed\n"
    lines = ["Sample %s: %d x %s from %s (%s), %s total" % (s["status"].upper(), s["qty"], s["product"],
                                                           s["supplier"], s["quote"], money(s["total"])),
             "  budget: sample cap %s; this month spent %s of %s, %s left after this" % (
                 money(s["budget"]["sample_cap"]), money(s["budget"].get("spent_this_month") or 0),
                 money(s["budget"].get("monthly_cap") or 0), money(s["budget"].get("remaining_after") or 0))]
    if s["status"] == "proposed":
        lines += ["  Ask the user: " + s["question"],
                  "  The yes it needs, typed in the chat:  " + s["yes_line"],
                  "  A plain \"yes\" to that question counts too. Nothing is ordered until then."]
    elif s["status"] == "approved":
        lines += ["  Yes recorded %s: \"%s\"" % (s["yes_at"], s["yes_text"]),
                  "  The user places the order on %s themselves and types any card details." % s["url"],
                  "  Then log it: books.py add sample --ref %s --amount %.2f --note \"sample\"" % (s["quote"], s["total"])]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default="store", help="data folder (default store)")
    common.add_argument("--today", help="pretend today is YYYY-MM-DD")
    common.add_argument("--json", action="store_true", help="machine output")
    ap = argparse.ArgumentParser(description="Sourcer: suppliers compared, checked, and a sample proposed.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("add-quote", parents=[common], help="record a supplier quote")
    p.add_argument("--product", default="")
    p.add_argument("--supplier", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--unit-cost", required=True, type=float)
    p.add_argument("--ship", required=True, type=float, help="shipping per unit")
    p.add_argument("--moq", required=True, type=int)
    p.add_argument("--lead-days", required=True, type=int)
    p.add_argument("--rating", type=float)
    p.add_argument("--orders", type=int)
    p.add_argument("--cert", action="append", default=[])
    p.add_argument("--title", default="", help="the supplier's listing title, word for word")
    p.add_argument("--id", dest="qid", default="")
    p = sub.add_parser("compare", parents=[common], help="landed cost and margin, ranked")
    p.add_argument("--price", type=float)
    p = sub.add_parser("check", parents=[common], help="trademark, counterfeit and safety-mark flags")
    p.add_argument("--category", action="append", default=[], choices=sorted(CATEGORIES))
    p.add_argument("--market", action="append", default=[], choices=["US", "EU", "us", "eu"])
    p = sub.add_parser("pick", parents=[common], help="choose the supplier, write product.json")
    p.add_argument("quote")
    p.add_argument("--price", type=float)
    p = sub.add_parser("sample", parents=[common], help="propose a sample order and record the yes")
    p.add_argument("action", choices=["propose", "yes", "cancel", "show"])
    p.add_argument("--quote")
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--total", type=float, help="the supplier's sample total, if not unit + shipping")
    p.add_argument("--text", help="the user's reply, word for word (sample yes)")
    p.add_argument("--category", action="append", default=[], choices=sorted(CATEGORIES))
    p.add_argument("--market", action="append", default=[], choices=["US", "EU", "us", "eu"])
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return run(args)
    except SourceError as exc:
        sys.stderr.write("source: %s\n" % exc)
        return 1


def out(args, obj, text):
    if args.json:
        print(json.dumps(obj, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(text)


def run(args):
    today = today_from(args.today)
    cfg = load_config(args.dir)
    data = load_suppliers(args.dir)
    path = os.path.join(args.dir, "suppliers.json")

    if args.cmd == "add-quote":
        q = make_quote(args.supplier, args.url, args.unit_cost, args.ship, args.moq, args.lead_days,
                       args.rating, args.orders, args.cert, args.title, args.qid)
        q["added"] = today.isoformat()
        add_quote(data, q, args.product)
        write_json(path, data)
        out(args, q, "added %s %s: %s + %s shipping = %s landed, MOQ %d, %d days\n" % (
            q["id"], q["supplier"], money(q["unit_cost"]), money(q["ship_per_unit"]), money(q["landed"]), q["moq"],
            q["lead_days"]))
        return 0

    if not data["quotes"] and args.cmd != "sample":
        raise SourceError("no quotes yet in %s: `source.py add-quote` first" % path)
    names = viral_names(args.dir)

    if args.cmd == "compare":
        price = target_price(args.dir, args.price)
        flags, _, _ = check_quotes(data, cfg, store_names=names)
        rows = compare(data, price, cfg, flags)
        write_json(path, data)
        out(args, {"price": price, "rows": rows}, render_compare(rows, price, cfg, data["product"]))
        return 0

    if args.cmd == "check":
        flags, cats, markets = check_quotes(data, cfg, args.category or None, args.market or None, names)
        write_json(path, data)
        out(args, {"categories": cats, "markets": markets, "flags": flags}, render_check(data, flags, cats, markets))
        return 0 if not any(f["level"] == "stop" for fl in flags.values() for f in fl) else 1

    if args.cmd == "pick":
        q, prod = pick(data, args.dir, args.quote, cfg, args.price)
        write_json(path, data)
        out(args, prod, "picked %s %s; product.json: %s, cost %s%s\n" % (
            q["id"], q["supplier"], prod["name"], money(prod["cost"]),
            ", price %s" % money(prod["price"]) if prod.get("price") else ""))
        return 0

    # sample
    if args.action == "show":
        out(args, data.get("sample") or {}, render_sample(data.get("sample")))
        return 0
    if args.action == "cancel":
        if not data.get("sample"):
            raise SourceError("no sample to cancel")
        data["sample"]["status"] = "cancelled"
        write_json(path, data)
        out(args, data["sample"], "sample proposal cancelled\n")
        return 0
    if args.action == "propose":
        qid = args.quote or data.get("picked")
        if not qid:
            raise SourceError("which quote? --quote ID (or `source.py pick ID` first)")
        flags, _, _ = check_quotes(data, cfg, args.category or None, args.market or None, names)
        s = propose_sample(data, args.dir, qid, args.qty, args.total, cfg, today, flags)
        write_json(path, data)
        out(args, s, render_sample(s))
        return 0
    if not args.text:
        raise SourceError("sample yes needs --text \"the user's reply, word for word\"")
    now = datetime.datetime.now().replace(microsecond=0).isoformat() if not args.today else today.isoformat()
    s, why = record_yes(data, args.text, now)
    write_json(path, data)
    out(args, s, "Recorded: %s.\n" % why + render_sample(s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
