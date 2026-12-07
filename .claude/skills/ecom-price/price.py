#!/usr/bin/env python3
"""Pricer for ecom-price. Standard library only, no network.

Works out what one sale really leaves you after the product, the shipping and
the payment fee, what you can pay for a customer, whether a bundle still makes
money, a charm price, and whether a "compare at" (was) price is honest.

    python3 price.py margin [--price 49] [--cost 6.80] [--ship 2.10]
    python3 price.py suggest [--cost 6.80] [--ship 2.10] [--target-margin 60]
    python3 price.py bundle --buy 2 --get 1 [--price 49]
    python3 price.py tiers [--price 49]                      # 1, 2 and 3 units, and buy 2 get 1
    python3 price.py compare [--compare-at 89] [--price 49]  # is the "was" price honest?
    python3 price.py all [--write]                           # everything above for store/product.json
    add --dir DIR (data folder, default store), --json, --today YYYY-MM-DD

Reads store/product.json (price, cost, compare_at, bundle, price_history,
ship_per_unit) and store/config.json (pricing.*, niche.price_band,
store.currency). A flag wins over the file. `all --write` writes price,
bundle and compare_at_check back into store/product.json.

margin
  fee           payment_fee_pct % of the charge + payment_fee_fixed, per order,
                rounded to the cent. Default 2.9% + $0.30: Stripe's standard
                US online card rate for domestic cards (+1.5% international
                cards, +1% if currency conversion is needed). Payment Links
                cost nothing extra on standard pricing.
                Source: https://stripe.com/pricing (checked 2026-12-06, check
                current: the page shows the rate for your country).
  landed        cost + ship (the supplier's shipping per unit)
  profit        price - landed - fee            (before ads, apps, refunds)
  margin        profit / price
  break-even ROAS   price / profit: below this, ads lose money
  max CPA           profit: the most one customer can cost and break even
  target CPA        profit - target_margin_pct x price: what an order may
                    cost in ads and still keep your target margin
suggest
  lowest price with margin >= target: (landed + fixed) / (1 - target - pct),
  then the charm price at or above it (ends in 9: 24.80 -> 29, 52 -> 59),
  then checked against niche.price_band.
bundle
  "buy B get G": charge B x price, ship B + G units, one payment fee. The
  honest discount is G / (B + G) of the units. A bundle that loses money,
  or makes less per order than one unit, is flagged.
compare (fake "was" prices)
  A compare-at price is only honest if you really offered the product at
  that price, openly, in good faith, for a reasonably substantial period
  (FTC Guides Against Deceptive Pricing, 16 CFR 233.1,
  https://www.law.cornell.edu/cfr/text/16/233.1 and
  https://www.ecfr.gov/current/title-16/chapter-I/subchapter-B/part-233).
  The FTC sets no number of days. This tool's own conservative rule: at
  least pricing.compare_at_min_days (default 30) days at or above that
  price in product.json price_history, the last of them within
  pricing.compare_at_window_days (default 90) of today. A competitor's
  price, a "retail value" or the supplier's suggested price does not count.
  FAIL means: do not show it. ecom-build will not render it.

Not financial or legal advice. Fees change: your processor's statement wins.
"""

import argparse
import datetime
import json
import math
import os
import sys

DEFAULTS = {"payment_fee_pct": 2.9, "payment_fee_fixed": 0.30, "target_margin_pct": 60.0, "charm": True,
            "compare_at_min_days": 30, "compare_at_window_days": 90, "currency": "USD", "price_band": None}
SYMBOLS = {"USD": "$", "CAD": "CA$", "AUD": "A$", "EUR": "€", "GBP": "£", "NZD": "NZ$"}
FEE_SOURCE = "https://stripe.com/pricing"
FTC_PRICING = "https://www.law.cornell.edu/cfr/text/16/233.1"
EPS = 1e-9


class PriceError(Exception):
    pass


# ---------- helpers ----------

def cents(x):
    """Round half up to the cent."""
    return math.floor(float(x) * 100 + 0.5 + EPS) / 100.0


def money(x, currency="USD"):
    x = float(x)
    sign = "-" if x < -0.004 else ""
    return sign + SYMBOLS.get(currency, currency + " ") + "{:,.2f}".format(abs(x))


def num(v, default=None):
    if v is None or str(v).strip() == "":
        return default
    try:
        return float(str(v).replace("$", "").replace(",", ""))
    except ValueError:
        raise PriceError("not a number: %r" % (v,))


def parse_date(s, what="date"):
    try:
        return datetime.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise PriceError("%s must be YYYY-MM-DD, got %r" % (what, s))


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise PriceError("%s is not valid JSON: %s" % (path, e))


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def settings(cfg):
    """The keys this tool uses from store/config.json, each defaulted if missing."""
    cfg = cfg or {}
    p, n, s = (cfg.get("pricing") or {}), (cfg.get("niche") or {}), (cfg.get("store") or {})
    out = dict(DEFAULTS)
    for k in ("payment_fee_pct", "payment_fee_fixed", "target_margin_pct", "charm", "compare_at_min_days",
              "compare_at_window_days"):
        if p.get(k) is not None:
            out[k] = p[k]
    if s.get("currency"):
        out["currency"] = s["currency"]
    if n.get("price_band"):
        out["price_band"] = [float(x) for x in n["price_band"]]
    return out


# ---------- the math ----------

def fee(amount, s):
    """Payment fee on one charge."""
    if amount <= 0:
        return 0.0
    return cents(amount * float(s["payment_fee_pct"]) / 100.0 + float(s["payment_fee_fixed"]))


def margin(price, cost, ship, s):
    if price is None or price <= 0:
        raise PriceError("price must be more than 0")
    if cost is None:
        raise PriceError("no cost: pass --cost or run /ecom-source so product.json has one")
    ship = ship or 0.0
    landed = cents(cost + ship)
    f = fee(price, s)
    profit = cents(price - landed - f)
    target = float(s["target_margin_pct"]) / 100.0
    target_cpa = cents(profit - target * price)
    return {
        "price": cents(price), "cost": cents(cost), "ship": cents(ship), "landed": landed, "fee": f,
        "fee_rule": "%s%% + %s" % (_n(s["payment_fee_pct"]), money(s["payment_fee_fixed"], s["currency"])),
        "profit": profit, "margin_pct": round(profit / price * 100.0, 1),
        "break_even_roas": round(price / profit, 2) if profit > 0 else None,
        "max_cpa": profit if profit > 0 else 0.0,
        "target_margin_pct": float(s["target_margin_pct"]),
        "target_cpa": target_cpa if target_cpa > 0 else 0.0,
        "target_roas": round(price / target_cpa, 2) if target_cpa > 0 else None,
        "loses_money": profit <= 0,
    }


def charm(p):
    """The smallest price ending in 9 at or above p (under 10: x.99)."""
    p = cents(p)
    if p < 10:
        c = math.floor(p) + 0.99
        return cents(c if c + EPS >= p else c + 1)
    whole = int(math.ceil(p - EPS))
    while whole % 10 != 9:
        whole += 1
    return float(whole)


def suggest(cost, ship, s):
    if cost is None:
        raise PriceError("no cost: pass --cost or run /ecom-source first")
    landed = cents(cost + (ship or 0.0))
    target = float(s["target_margin_pct"]) / 100.0
    pct = float(s["payment_fee_pct"]) / 100.0
    if target + pct >= 1:
        raise PriceError("target margin + fee is 100% or more: lower pricing.target_margin_pct")
    floor = cents((landed + float(s["payment_fee_fixed"])) / (1 - target - pct) + 0.004)
    price = charm(floor) if s.get("charm", True) else floor
    band = s.get("price_band")
    notes = []
    if band:
        if price < band[0]:
            notes.append("under your price band %s-%s: you could charge more if the market does"
                         % (money(band[0], s["currency"]), money(band[1], s["currency"])))
        elif price > band[1]:
            notes.append("over your price band %s-%s: at your target margin this product is too expensive to "
                         "be an impulse buy" % (money(band[0], s["currency"]), money(band[1], s["currency"])))
    return {"landed": landed, "floor": floor, "suggested": price, "target_margin_pct": target * 100,
            "at_suggested": margin(price, cost, ship, s), "notes": notes}


def bundle(price, cost, ship, buy, get, s, charge=None):
    """Buy `buy`, get `get` free (or `charge` for buy+get units if given)."""
    if buy < 1 or get < 0:
        raise PriceError("--buy must be 1 or more and --get 0 or more")
    units = buy + get
    charge = cents(charge if charge is not None else price * buy)
    landed = cents((cost + (ship or 0.0)) * units)
    f = fee(charge, s)
    profit = cents(charge - landed - f)
    single = margin(price, cost, ship, s)
    flags = []
    if profit <= 0:
        flags.append("LOSES MONEY: %s per order" % money(profit, s["currency"]))
    elif profit < single["profit"]:
        flags.append("makes less per order (%s) than one unit alone (%s)"
                     % (money(profit, s["currency"]), money(single["profit"], s["currency"])))
    label = ("Buy %d, get %d free" % (buy, get)) if get else ("%d for %s" % (buy, money(charge, s["currency"])))
    return {"label": label, "buy": buy, "get": get, "units": units, "charge": charge,
            "per_unit": cents(charge / units), "discount_pct": round((1 - charge / (price * units)) * 100, 1),
            "landed": landed, "fee": f, "profit": profit, "margin_pct": round(profit / charge * 100.0, 1),
            "break_even_roas": round(charge / profit, 2) if profit > 0 else None,
            "vs_single": cents(profit - single["profit"]), "flags": flags}


def tiers(price, cost, ship, s):
    rows = [bundle(price, cost, ship, q, 0, s) for q in (1, 2, 3)]
    rows[0]["label"] = "1 for %s" % money(price, s["currency"])
    rows.append(bundle(price, cost, ship, 2, 1, s))
    return rows


def compare_at_check(product, s, today):
    """Is product['compare_at'] an honest former price? Returns {verdict, show, reasons, days}.

    verdict: NONE (no compare-at), PASS (show it), FAIL (do not show it)."""
    product = product or {}
    price = num(product.get("price"))
    was = num(product.get("compare_at"))
    if not was:
        return {"verdict": "NONE", "show": False, "reasons": ["no compare-at price set"], "days": 0}
    if price is not None and was <= price:
        return {"verdict": "FAIL", "show": False, "days": 0,
                "reasons": ["compare-at %s is not above the price %s" % (money(was), money(price))]}
    min_days = int(s["compare_at_min_days"])
    window = int(s["compare_at_window_days"])
    days, last_end, bad = 0, None, []
    for i, row in enumerate(product.get("price_history") or []):
        p = num(row.get("price"))
        if p is None or not row.get("from"):
            bad.append("price_history[%d] needs price and from" % i)
            continue
        start = parse_date(row["from"], "price_history from")
        end = parse_date(row["to"], "price_history to") if row.get("to") else today
        if end > today:
            end = today
        if p + EPS >= was and end >= start:
            days += (end - start).days + 1
            last_end = end if last_end is None or end > last_end else last_end
    reasons = list(bad)
    if days == 0:
        reasons.append("no record that you ever sold it at %s yourself: a competitor's price, a 'retail value' "
                       "or a supplier's suggested price is not your former price" % money(was))
    elif days < min_days:
        reasons.append("offered at %s for %d day%s, under %d (pricing.compare_at_min_days)"
                       % (money(was), days, "" if days == 1 else "s", min_days))
    if last_end is not None and (today - last_end).days > window:
        reasons.append("last offered at %s on %s, more than %d days ago (pricing.compare_at_window_days)"
                       % (money(was), last_end.isoformat(), window))
    ok = days >= min_days and last_end is not None and (today - last_end).days <= window and not bad
    if ok:
        reasons = ["offered at %s for %d days, last on %s" % (money(was), days, last_end.isoformat())]
    return {"verdict": "PASS" if ok else "FAIL", "show": ok, "reasons": reasons, "days": days,
            "source": FTC_PRICING}


# ---------- reports ----------

def _n(x):
    x = float(x)
    return ("%d" % x) if x == int(x) else ("%s" % x)


def margin_report(m, s):
    c = s["currency"]
    lines = [
        "  price                                       %12s" % money(m["price"], c),
        "  product %-35s %12s" % ("", "-" + money(m["cost"], c)),
        "  shipping to customer (supplier)             %12s" % ("-" + money(m["ship"], c)),
        "  payment fee (%s)%s %12s" % (m["fee_rule"], " " * max(1, 29 - len(m["fee_rule"])), "-" + money(m["fee"], c)),
        "  profit per order, before ads                %12s  (%s%% margin)" % (money(m["profit"], c), m["margin_pct"]),
    ]
    if m["loses_money"]:
        lines.append("  LOSES MONEY at this price before a single ad.")
    else:
        lines.append("  break-even ROAS %.2f: every %s of ads must bring %s in sales or you lose money"
                     % (m["break_even_roas"], money(1, c), money(m["break_even_roas"], c)))
        lines.append("  max CPA %s: the most one order can cost in ads and break even" % money(m["max_cpa"], c))
        if m["target_cpa"] > 0:
            lines.append("  to keep your %s%% margin: CPA under %s (ROAS %.2f or better)"
                         % (_n(m["target_margin_pct"]), money(m["target_cpa"], c), m["target_roas"]))
        else:
            lines.append("  at this price there is no ad budget left at your %s%% target margin"
                         % _n(m["target_margin_pct"]))
    return "\n".join(lines)


def bundle_line(b, c):
    flag = ("  <- " + "; ".join(b["flags"])) if b["flags"] else ""
    return "  %-22s %d unit%s  charge %9s  %8s/unit  fee %6s  profit %9s  ROAS %s%s" % (
        b["label"], b["units"], " " if b["units"] == 1 else "s", money(b["charge"], c), money(b["per_unit"], c),
        money(b["fee"], c), money(b["profit"], c),
        ("%.2f" % b["break_even_roas"]) if b["break_even_roas"] else "n/a", flag)


def compare_report(r, product, c):
    if r["verdict"] == "NONE":
        return "  compare-at: none set (nothing to check)"
    head = "  compare-at %s: %s" % (money(num(product.get("compare_at")), c),
                                    "PASS, you may show it" if r["show"] else "FAIL, do not show it")
    return "\n".join([head] + ["    " + x for x in r["reasons"]] +
                     ([] if r["show"] else ["    rule: 16 CFR 233.1 (former price comparisons), " + FTC_PRICING]))


# ---------- CLI ----------

def load_inputs(d):
    cfg = read_json(os.path.join(d, "config.json"), {}) or {}
    product = read_json(os.path.join(d, "product.json"), {}) or {}
    return settings(cfg), product


def pick(flag, product, key):
    return flag if flag is not None else num(product.get(key))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pricer: margin, ROAS, bundles, honest compare-at.")
    ap.add_argument("--dir", default="store")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("margin", "suggest", "bundle", "tiers", "compare", "all"):
        p = sub.add_parser(name)
        p.add_argument("--price", type=float)
        p.add_argument("--cost", type=float)
        p.add_argument("--ship", type=float)
        if name == "suggest":
            p.add_argument("--target-margin", type=float)
        if name == "bundle":
            p.add_argument("--buy", type=int, required=True)
            p.add_argument("--get", type=int, default=0)
            p.add_argument("--charge", type=float)
        if name == "compare":
            p.add_argument("--compare-at", type=float)
        if name == "all":
            p.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        today = parse_date(a.today, "--today") if a.today else datetime.date.today()
        s, product = load_inputs(a.dir)
        c = s["currency"]
        price = pick(a.price, product, "price")
        cost = pick(a.cost, product, "cost")
        ship = pick(a.ship, product, "ship_per_unit")
        if ship is None:
            ship = 0.0
        if a.cmd == "margin":
            m = margin(price, cost, ship, s)
            print(json.dumps(m, indent=2) if a.json else margin_report(m, s))
        elif a.cmd == "suggest":
            if a.target_margin is not None:
                s["target_margin_pct"] = a.target_margin
            r = suggest(cost, ship, s)
            if a.json:
                print(json.dumps(r, indent=2))
            else:
                print("  landed cost %s; lowest price for a %s%% margin %s; charm price %s"
                      % (money(r["landed"], c), _n(r["target_margin_pct"]), money(r["floor"], c),
                         money(r["suggested"], c)))
                for n in r["notes"]:
                    print("  note: " + n)
                print(margin_report(r["at_suggested"], s))
        elif a.cmd == "bundle":
            b = bundle(price, cost, ship, a.buy, a.get, s, a.charge)
            print(json.dumps(b, indent=2) if a.json else bundle_line(b, c))
        elif a.cmd == "tiers":
            rows = tiers(price, cost, ship, s)
            print(json.dumps(rows, indent=2) if a.json else "\n".join(bundle_line(b, c) for b in rows))
        elif a.cmd == "compare":
            if a.compare_at is not None:
                product = dict(product, compare_at=a.compare_at)
            if price is not None:
                product = dict(product, price=price)
            r = compare_at_check(product, s, today)
            print(json.dumps(r, indent=2) if a.json else compare_report(r, product, c))
            return 0 if r["verdict"] != "FAIL" else 2
        elif a.cmd == "all":
            m = margin(price, cost, ship, s)
            b = product.get("bundle") or {}
            buy, get = int(b.get("buy") or 2), int(b.get("get") if b.get("get") is not None else 1)
            bd = bundle(price, cost, ship, buy, get, s, num(b.get("price")))
            chk = compare_at_check(dict(product, price=price), s, today)
            out = {"margin": m, "bundle": bd, "compare_at": chk, "suggest": suggest(cost, ship, s)}
            if a.json:
                print(json.dumps(out, indent=2))
            else:
                print("ONE UNIT")
                print(margin_report(m, s))
                print("BUNDLE")
                print(bundle_line(bd, c))
                print("COMPARE-AT")
                print(compare_report(chk, product, c))
                sg = out["suggest"]
                print("FLOOR")
                print("  lowest charm price for a %s%% margin: %s" % (_n(sg["target_margin_pct"]),
                                                                       money(sg["suggested"], c)))
            if a.write:
                path = os.path.join(a.dir, "product.json")
                product["price"] = m["price"]
                nb = dict(b)
                nb.update({"buy": buy, "get": get, "price": bd["charge"], "label": bd["label"],
                           "units": bd["units"]})
                product["bundle"] = nb
                product["compare_at_check"] = {"verdict": chk["verdict"], "show": chk["show"],
                                               "checked": today.isoformat(), "reasons": chk["reasons"]}
                write_json(path, product)
                if not a.json:
                    print("Wrote price, bundle and compare_at_check to %s." % path)
        return 0
    except PriceError as e:
        print("price.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
