#!/usr/bin/env python3
"""Bookkeeper for ecom-skill: tracks every dollar. Standard library only, no network.

    python3 books.py add sale --ref 1001 --amount 49 --note "1x lamp"
    python3 books.py add cogs --ref 1001 --amount 8.90 --note "unit + shipping to customer"
    python3 books.py add ads --amount 120 --note "TikTok, week 1"
    python3 books.py add fee --ref 1001 --amount 1.72 --note "Stripe"
    python3 books.py pnl                       # profit and loss by month
    python3 books.py pnl --month 2026-12
    python3 books.py per-order                 # unit economics from the ledger
    python3 books.py check --amount 60         # would this spend fit the monthly cap? (exit 0 / 1)

Every command takes --dir (the data folder, default store), --json and --today YYYY-MM-DD.

The ledger is store/ledger.csv with the header date,type,ref,amount,note. type is one of
sale, refund, cogs, shipping, fee, ads, app, sample, other. amount is always positive: the type
says which way the money went. ref ties a row to an order (sale, refund, cogs, fee) or to a
supplier quote (sample). Other skills append rows too.

Payment fees. When a month has sale rows but no fee rows, pnl estimates the card fee per sale
from config "pricing": payment_fee_pct and payment_fee_fixed (default 2.9% + $0.30, Stripe's
standard US online card rate, https://stripe.com/us/pricing, checked 2026-12-06; international
cards and currency conversion cost more; check current). The estimate is labelled as one.
Log the real fees from your payout report as fee rows and the estimate goes away. On a refund,
Stripe keeps the original fee ("The payment processing ... fees from the original transaction
are not returned", https://stripe.com/pricing, checked 2026-12-06), so pnl does not give it back.

Spend and the monthly cap. "Spend" is money you put in: cogs, shipping, ads, app, sample and
other rows (fees come out of sales, refunds go back to customers). check_spend blocks a new
spend when this calendar month's spend plus the new amount is over budget.monthly_cap.

Shared API (ecom-source imports this file):

    load_config(data_dir) -> dict
    read_ledger(path) -> list of dict
    check_spend(config, ledger, amount, today) -> {"verdict", "ok", "reasons", "spent_this_month",
        "cap", "remaining_after", "month", ...}

Not financial or tax advice. Sales tax and VAT: ask your own accountant.
"""

import argparse
import copy
import csv
import datetime
import json
import os
import sys

DEFAULTS = {
    "store": {"name": "", "domain": "", "currency": "USD"},
    "budget": {"monthly_cap": 500.0, "sample_cap": 60.0},
    "pricing": {"payment_fee_pct": 2.9, "payment_fee_fixed": 0.30},
}
LEDGER_HEADER = ["date", "type", "ref", "amount", "note"]
TYPES = ("sale", "refund", "cogs", "shipping", "fee", "ads", "app", "sample", "other")
SPEND_TYPES = ("cogs", "shipping", "ads", "app", "sample", "other")
CENT = 0.005


class BooksError(ValueError):
    pass


# ---------------------------------------------------------------- config and ledger

def load_config(data_dir):
    """store/config.json merged over the defaults, section by section. A missing file gives the
    defaults. Keys that came from the defaults are listed in config["_defaults_used"]."""
    cfg = copy.deepcopy(DEFAULTS)
    path = os.path.join(data_dir or ".", "config.json")
    user = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                user = json.load(fh)
        except ValueError as e:
            raise BooksError("%s is not valid JSON: %s" % (path, e))
        if not isinstance(user, dict):
            raise BooksError("%s must be a JSON object" % path)
    for key, value in user.items():
        if key in cfg and isinstance(cfg[key], dict) and isinstance(value, dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    used = []
    for section, keys in DEFAULTS.items():
        given = user.get(section) if isinstance(user.get(section), dict) else {}
        for k in keys:
            if k not in given:
                used.append("%s.%s" % (section, k))
    cfg["_defaults_used"] = used
    cfg["_path"] = path if os.path.exists(path) else ""
    return cfg


def _num(x, default=0.0):
    if x is None or x == "":
        return default
    try:
        return float(str(x).replace("$", "").replace(",", "").strip())
    except ValueError:
        return default


def read_ledger(path):
    """Rows of ledger.csv with amount as a float and type lower-cased. Accepts the folder too.
    Missing file: []."""
    if path and os.path.isdir(path):
        path = os.path.join(path, "ledger.csv")
    if not path or not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if not any((v or "").strip() for v in r.values() if isinstance(v, str)):
                continue
            row = dict((k, (v or "").strip() if isinstance(v, str) else v) for k, v in r.items() if k)
            row["type"] = row.get("type", "").lower()
            row["amount"] = _num(row.get("amount"))
            rows.append(row)
    return rows


def append_ledger(path, row):
    """Append one row, writing the header if the file is new."""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=LEDGER_HEADER, extrasaction="ignore")
        if new:
            w.writeheader()
        out = dict((k, row.get(k, "")) for k in LEDGER_HEADER)
        out["amount"] = "%.2f" % float(out["amount"])
        w.writerow(out)


def validate_row(row):
    """Raise BooksError for a row that cannot go in the ledger."""
    t = str(row.get("type", "")).lower()
    if t not in TYPES:
        raise BooksError("type must be one of %s, got %r" % (", ".join(TYPES), row.get("type")))
    amt = _num(row.get("amount"), None)
    if amt is None or amt <= 0:
        raise BooksError("amount must be a positive number (the type says which way it went), got %r"
                         % (row.get("amount"),))
    _day(row.get("date"))
    return True


# ---------------------------------------------------------------- dates and money

def _day(today):
    if today is None or today == "":
        return datetime.date.today()
    if isinstance(today, datetime.datetime):
        return today.date()
    if isinstance(today, datetime.date):
        return today
    try:
        return datetime.datetime.strptime(str(today)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise BooksError("dates are YYYY-MM-DD, got %r" % (today,))


def month_of(today):
    return _day(today).strftime("%Y-%m")


def money(x):
    x = float(x)
    s = "{:,.2f}".format(abs(x))
    return ("-$" if x < -CENT else "$") + s


def fee_rate(config):
    p = (config or {}).get("pricing") or {}
    pct = _num(p.get("payment_fee_pct"), DEFAULTS["pricing"]["payment_fee_pct"])
    fixed = _num(p.get("payment_fee_fixed"), DEFAULTS["pricing"]["payment_fee_fixed"])
    return pct, fixed


def card_fee(amount, config=None):
    """The estimated card fee on one payment: pct% of it plus the fixed part."""
    pct, fixed = fee_rate(config)
    return round(float(amount) * pct / 100.0 + fixed, 2)


# ---------------------------------------------------------------- the spend check

def month_spend(ledger, today):
    """cogs + shipping + ads + app + sample + other in the calendar month of today."""
    m = month_of(today)
    return round(sum(_num(r.get("amount")) for r in ledger or []
                     if str(r.get("date", ""))[:7] == m and r.get("type") in SPEND_TYPES), 2)


def check_spend(config, ledger, amount, today):
    """Pure function. PASS or BLOCK for one planned spend against budget.monthly_cap.

    ledger is a list of rows (read_ledger) or a path to ledger.csv / the data folder."""
    if isinstance(ledger, str):
        ledger = read_ledger(ledger)
    ledger = ledger or []
    b = copy.deepcopy(DEFAULTS["budget"])
    b.update((config or {}).get("budget") or {})
    cap = _num(b.get("monthly_cap"), DEFAULTS["budget"]["monthly_cap"])
    reasons = []
    amt = _num(amount, None)
    if amt is None or amt <= 0:
        reasons.append("format: the amount must be a positive number, got %r" % (amount,))
        amt = 0.0
    spent = month_spend(ledger, today)
    after = round(cap - spent - amt, 2)
    if amt and spent + amt > cap + CENT:
        reasons.append("monthly cap: %s spent in %s plus this %s is %s, over your %s cap"
                       % (money(spent), _day(today).strftime("%B %Y"), money(amt), money(spent + amt),
                          money(cap)))
    return {
        "verdict": "BLOCK" if reasons else "PASS",
        "ok": not reasons,
        "reasons": reasons,
        "amount": round(amt, 2),
        "spent_this_month": spent,
        "cap": cap,
        "remaining_after": after,
        "month": month_of(today),
    }


# ---------------------------------------------------------------- profit and loss

def pnl(config, ledger, month=None):
    """Profit and loss per calendar month, oldest first. One dict per month."""
    months = {}
    for r in ledger or []:
        m = str(r.get("date", ""))[:7]
        if len(m) != 7 or (month and m != month):
            continue
        t = r.get("type")
        if t not in TYPES:
            continue
        d = months.setdefault(m, dict((k, 0.0) for k in TYPES))
        d.setdefault("_sales", 0)
        d[t] += _num(r.get("amount"))
        if t == "sale":
            d["_sales"] += 1
            d.setdefault("_sale_amounts", []).append(_num(r.get("amount")))
    out = []
    for m in sorted(months):
        d = months[m]
        revenue = d["sale"] - d["refund"]
        fees = d["fee"]
        estimated = False
        if d["_sales"] and fees == 0:
            fees = sum(card_fee(a, config) for a in d.get("_sale_amounts", []))
            estimated = True
        cogs = d["cogs"] + d["shipping"]
        gross = revenue - cogs - fees
        spend = d["ads"] + d["app"] + d["sample"] + d["other"]
        profit = gross - spend
        out.append({
            "month": m,
            "orders": d["_sales"],
            "sales": round(d["sale"], 2),
            "refunds": round(d["refund"], 2),
            "revenue": round(revenue, 2),
            "cogs": round(d["cogs"], 2),
            "shipping": round(d["shipping"], 2),
            "fees": round(fees, 2),
            "fees_estimated": estimated,
            "gross_profit": round(gross, 2),
            "ads": round(d["ads"], 2),
            "apps": round(d["app"], 2),
            "samples": round(d["sample"], 2),
            "other": round(d["other"], 2),
            "profit": round(profit, 2),
            "margin_pct": round(100.0 * profit / revenue, 1) if revenue > CENT else None,
        })
    return out


def per_order(config, ledger, month=None):
    """Unit economics from the ledger: totals divided by the number of sale rows (orders)."""
    months = pnl(config, ledger, month)
    if not months:
        return {"orders": 0}
    tot = {}
    for m in months:
        for k, v in m.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                tot[k] = tot.get(k, 0) + v
    n = int(tot.get("orders", 0))
    res = {"orders": n, "months": [m["month"] for m in months],
           "fees_estimated": any(m["fees_estimated"] for m in months)}
    if not n:
        return res
    for k in ("revenue", "cogs", "shipping", "fees", "ads", "profit"):
        res[k] = round(tot.get(k, 0.0) / n, 2)
    res["other_spend"] = round((tot.get("apps", 0) + tot.get("samples", 0) + tot.get("other", 0)) / n, 2)
    res["margin_pct"] = round(100.0 * tot["profit"] / tot["revenue"], 1) if tot.get("revenue", 0) > CENT else None
    contribution = tot.get("revenue", 0) - tot.get("cogs", 0) - tot.get("shipping", 0) - tot.get("fees", 0)
    res["contribution"] = round(contribution / n, 2)
    res["ad_cost_per_order"] = res["ads"]
    res["break_even_roas"] = (round(tot["revenue"] / contribution, 2) if contribution > CENT else None)
    res["roas"] = round(tot["revenue"] / tot["ads"], 2) if tot.get("ads", 0) > CENT else None
    return res


# ---------------------------------------------------------------- reports

def pnl_report(rows, cfg):
    if not rows:
        return "No ledger rows yet. Nothing to report: add sales and costs first (books.py add ...)."
    lines = []
    for m in rows:
        lines.append("%s  (%d order%s)" % (datetime.datetime.strptime(m["month"], "%Y-%m").strftime("%B %Y"),
                                           m["orders"], "" if m["orders"] == 1 else "s"))
        lines.append("  sales            %s" % money(m["sales"]))
        lines.append("  refunds         -%s" % money(m["refunds"]))
        lines.append("  revenue          %s" % money(m["revenue"]))
        lines.append("  product cost    -%s" % money(m["cogs"]))
        lines.append("  shipping        -%s" % money(m["shipping"]))
        pct, fixed = fee_rate(cfg)
        lines.append("  payment fees    -%s%s" % (money(m["fees"]), "  (estimate: %s%% + %s per sale)"
                                                  % (_fmt(pct), money(fixed)) if m["fees_estimated"] else ""))
        lines.append("  gross profit     %s" % money(m["gross_profit"]))
        lines.append("  ads             -%s" % money(m["ads"]))
        lines.append("  apps            -%s" % money(m["apps"]))
        lines.append("  samples, other  -%s" % money(m["samples"] + m["other"]))
        lines.append("  profit           %s%s" % (money(m["profit"]), "  (%s%% of revenue)" % _fmt(m["margin_pct"])
                                                  if m["margin_pct"] is not None else ""))
    lines.append("Not financial or tax advice. Sales tax and VAT: ask your accountant.")
    return "\n".join(lines)


def per_order_report(res):
    if not res.get("orders"):
        return "No sales in the ledger yet. No orders, no unit economics."
    lines = ["Per order, over %d order%s (%s)" % (res["orders"], "" if res["orders"] == 1 else "s",
                                                  ", ".join(res["months"]))]
    lines.append("  revenue          %s" % money(res["revenue"]))
    lines.append("  product cost    -%s" % money(res["cogs"]))
    lines.append("  shipping        -%s" % money(res["shipping"]))
    lines.append("  payment fees    -%s%s" % (money(res["fees"]), "  (estimate)" if res["fees_estimated"] else ""))
    lines.append("  contribution     %s  (before ads)" % money(res["contribution"]))
    lines.append("  ads             -%s" % money(res["ads"]))
    lines.append("  apps, other     -%s" % money(res["other_spend"]))
    lines.append("  profit           %s%s" % (money(res["profit"]), "  (%s%% of revenue)" % _fmt(res["margin_pct"])
                                              if res["margin_pct"] is not None else ""))
    if res.get("roas") is not None:
        lines.append("  ROAS %sx, break-even ROAS %sx" % (_fmt(res["roas"]), _fmt(res["break_even_roas"])))
    lines.append("Not financial advice.")
    return "\n".join(lines)


def check_report(res):
    lines = ["%s  spend %s" % (res["verdict"], money(res["amount"]))]
    lines.append("  spent this month  %s of %s (%s)" % (money(res["spent_this_month"]), money(res["cap"]),
                                                        res["month"]))
    lines.append("  left after this   %s" % money(res["remaining_after"]))
    for r in res["reasons"]:
        lines.append("  - " + r)
    if res["ok"]:
        lines.append("Within your cap. This is a rules check, not a yes: nothing is paid until you say yes.")
    else:
        lines.append("Blocked. Nothing over your cap gets paid. Change the plan or, if you decide to, the cap.")
    return "\n".join(lines)


def _fmt(x):
    if x is None:
        return "-"
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x).rstrip("0").rstrip(".")


# ---------------------------------------------------------------- CLI

def _common(p):
    p.add_argument("--dir", default="store", help="the data folder (default store)")
    p.add_argument("--today", help="YYYY-MM-DD (default: today)")
    p.add_argument("--json", action="store_true")


def _defaults_note(cfg, sections):
    used = [k for k in cfg.get("_defaults_used", []) if k.split(".")[0] in sections]
    if not cfg.get("_path"):
        print("No store/config.json yet: using the defaults. Copy ecom-books/config.example.json there.",
              file=sys.stderr)
    elif used:
        print("Defaults used for: %s" % ", ".join(used), file=sys.stderr)


def cmd_add(a):
    cfg = load_config(a.dir)
    day = _day(a.date or a.today).isoformat()
    row = {"date": day, "type": a.type, "ref": a.ref or "", "amount": a.amount, "note": a.note or ""}
    validate_row(row)
    path = os.path.join(a.dir, "ledger.csv")
    append_ledger(path, row)
    out = {"added": row}
    if a.type in SPEND_TYPES:
        s = month_spend(read_ledger(path), day)
        cap = _num(cfg["budget"].get("monthly_cap"))
        out.update(spent_this_month=s, cap=cap, over_cap=s > cap + CENT)
    if a.json:
        print(json.dumps(out, indent=2))
        return 0
    print("Added %s %s%s on %s." % (a.type, money(a.amount), (" (" + row["ref"] + ")") if row["ref"] else "", day))
    if "cap" in out:
        print("Spent in %s: %s of your %s cap." % (month_of(day), money(out["spent_this_month"]), money(out["cap"])))
        if out["over_cap"]:
            print("WARNING: this month is over your %s cap." % money(out["cap"]))
    return 0


def cmd_pnl(a):
    cfg = load_config(a.dir)
    rows = pnl(cfg, read_ledger(os.path.join(a.dir, "ledger.csv")), a.month)
    if a.json:
        print(json.dumps({"months": rows, "defaults_used": cfg["_defaults_used"]}, indent=2))
    else:
        print(pnl_report(rows, cfg))
        _defaults_note(cfg, ("pricing",))
    return 0


def cmd_per_order(a):
    cfg = load_config(a.dir)
    res = per_order(cfg, read_ledger(os.path.join(a.dir, "ledger.csv")), a.month)
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        print(per_order_report(res))
        _defaults_note(cfg, ("pricing",))
    return 0


def cmd_check(a):
    cfg = load_config(a.dir)
    res = check_spend(cfg, read_ledger(os.path.join(a.dir, "ledger.csv")), a.amount, a.today)
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        print(check_report(res))
        _defaults_note(cfg, ("budget",))
    return 0 if res["ok"] else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bookkeeper (ecom-books): tracks every dollar.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("add", help="append one row to store/ledger.csv")
    _common(p)
    p.add_argument("type", choices=TYPES)
    p.add_argument("--amount", type=float, required=True, help="positive; the type says which way")
    p.add_argument("--ref", help="order id, quote id or invoice number")
    p.add_argument("--note")
    p.add_argument("--date", help="YYYY-MM-DD (default: --today or today)")
    p = sub.add_parser("pnl", help="profit and loss by month")
    _common(p)
    p.add_argument("--month", help="YYYY-MM (default: every month)")
    p = sub.add_parser("per-order", help="unit economics per order, from the ledger")
    _common(p)
    p.add_argument("--month", help="YYYY-MM (default: every month)")
    p = sub.add_parser("check", help="would this spend fit the monthly cap? (exit 0 PASS / 1 BLOCK)")
    _common(p)
    p.add_argument("--amount", type=float, required=True)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"add": cmd_add, "pnl": cmd_pnl, "per-order": cmd_per_order, "check": cmd_check}[a.cmd](a)
    except BooksError as e:
        print("books.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
