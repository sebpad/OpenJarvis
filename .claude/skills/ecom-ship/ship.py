#!/usr/bin/env python3
"""Shipper for ecom-skill: ships every order, and says so when one is late. Stdlib only, no network.

    python3 ship.py import export.csv                       # merge an order export into store/orders.csv
    python3 ship.py import export.csv --map "order_id=Order,date=Paid at,email=Buyer email"
    python3 ship.py track 1002 --carrier "YunExpress" --tracking YT123 --shipped-on 2026-12-04
    python3 ship.py delivered 1001 --on 2026-12-15
    python3 ship.py late                                    # orders past their promise, with the fix
    python3 ship.py status                                  # counts by status and by carrier
    python3 ship.py promise                                 # the delivery text the site can show honestly

Every command takes --dir (the data folder, default store), --json and --today YYYY-MM-DD.

store/orders.csv has the header
order_id,date,email_hash,items,qty,total,status,supplier_ref,tracking,carrier,shipped_on,delivered_on
status is paid, shipped, delivered, refunded or cancelled (empty is worked out from the dates).
The raw email is never stored: import keeps a short SHA-256 hash of it, enough to match a
customer message to an order (ecom-support does) and nothing more.

import reads any CSV export. Columns are found by name (case does not matter): order_id from
order_id, order, order number, name, id; date from date, created at, created, paid at; email from
email, customer email; items from items, lineitem name, product, description; qty from qty,
quantity, lineitem quantity; total from total, amount. --map overrides any of them. Orders
already in orders.csv keep their tracking and dates; only new order ids are added.

The rules come from the "ship" section of store/config.json:

  supplier_lead_days   days the supplier takes to hand an order to the carrier (default 5)
  transit_days         [fastest, slowest] carrier days after that (default [7, 12])
  late_after_days      an order not delivered this many days after it was paid is late (default 18)

late lists three kinds: not shipped after supplier_lead_days, in transit longer than the slowest
transit_days, and not delivered after late_after_days. Not shipped after 30 days is marked
separately: under the FTC's Mail, Internet, or Telephone Order Merchandise Rule, with no time stated
you must have a reasonable basis to ship within 30 days, and when you cannot ship on time you must
ask the customer to agree to the delay or promptly refund them
(https://www.ftc.gov/business-guidance/resources/business-guide-ftcs-mail-internet-or-telephone-order-merchandise-rule,
checked 2026-12-06). That is US law; elsewhere, check your own. Not legal advice.

promise builds the delivery text from the config. Once 10 or more orders have been delivered it
also checks the promise against them: if the slowest 10% took longer than the promise says, it
says so and gives the honest number. It never writes "fast" or a date it cannot back.

This tool never contacts a customer or a carrier. Delay notices are drafted by ecom-support and
sent only after the store owner's yes.
"""

import argparse
import copy
import csv
import datetime
import hashlib
import json
import math
import os
import sys

DEFAULTS = {"ship": {"supplier_lead_days": 5, "transit_days": [7, 12], "late_after_days": 18}}
HEADER = ["order_id", "date", "email_hash", "items", "qty", "total", "status", "supplier_ref", "tracking",
          "carrier", "shipped_on", "delivered_on"]
STATUSES = ("paid", "shipped", "delivered", "refunded", "cancelled")
FTC_DAYS = 30
COLUMNS = {
    "order_id": ("order_id", "order id", "order", "order number", "order #", "name", "id"),
    "date": ("date", "created at", "created", "paid at", "created date (utc)", "order date"),
    "email": ("email", "customer email", "e-mail", "buyer email"),
    "items": ("items", "lineitem name", "product", "description", "item"),
    "qty": ("qty", "quantity", "lineitem quantity"),
    "total": ("total", "amount", "order total"),
    "supplier_ref": ("supplier_ref", "supplier order", "supplier ref"),
    "tracking": ("tracking", "tracking number"),
    "carrier": ("carrier", "tracking company"),
}


class ShipError(ValueError):
    pass


# ---------------------------------------------------------------- config, dates, files

def load_config(data_dir):
    cfg = copy.deepcopy(DEFAULTS)
    path = os.path.join(data_dir or ".", "config.json")
    user = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                user = json.load(fh)
        except ValueError as e:
            raise ShipError("%s is not valid JSON: %s" % (path, e))
    for key, value in (user or {}).items():
        if key in cfg and isinstance(cfg[key], dict) and isinstance(value, dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    given = user.get("ship") if isinstance(user.get("ship"), dict) else {}
    cfg["_defaults_used"] = ["ship.%s" % k for k in DEFAULTS["ship"] if k not in given]
    cfg["_path"] = path if os.path.exists(path) else ""
    return cfg


def rules(config):
    s = copy.deepcopy(DEFAULTS["ship"])
    s.update((config or {}).get("ship") or {})
    lead = int(s["supplier_lead_days"])
    t = s.get("transit_days") or DEFAULTS["ship"]["transit_days"]
    if isinstance(t, (int, float)):
        t = [t, t]
    fast, slow = int(t[0]), int(t[-1])
    if fast > slow:
        fast, slow = slow, fast
    return {"lead": lead, "fast": fast, "slow": slow, "late_after": int(s["late_after_days"])}


def _day(x):
    if x is None or x == "":
        return None
    if isinstance(x, datetime.datetime):
        return x.date()
    if isinstance(x, datetime.date):
        return x
    s = str(x).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass
    raise ShipError("dates are YYYY-MM-DD, got %r" % (x,))


def _today(x):
    return _day(x) or datetime.date.today()


def email_hash(email):
    e = str(email or "").strip().lower()
    return hashlib.sha256(e.encode("utf-8")).hexdigest()[:16] if e else ""


def read_orders(path):
    if path and os.path.isdir(path):
        path = os.path.join(path, "orders.csv")
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = []
        for r in csv.DictReader(fh):
            row = dict((k, (r.get(k) or "").strip()) for k in HEADER)
            if row["order_id"]:
                rows.append(row)
        return rows


def write_orders(path, rows):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=HEADER, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(dict((k, r.get(k, "")) for k in HEADER))
    os.replace(tmp, path)


# ---------------------------------------------------------------- import

def parse_map(text):
    out = {}
    for part in (text or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def normalise(raw_rows, mapping=None):
    """Export rows (dicts) -> orders.csv rows. Emails are hashed, never kept."""
    mapping = mapping or {}
    if not raw_rows:
        return []
    cols = dict((c.strip().lower(), c) for c in raw_rows[0].keys() if c)
    pick = {}
    for field, names in COLUMNS.items():
        if field in mapping:
            want = mapping[field].strip().lower()
            if want not in cols:
                raise ShipError("--map %s=%s: no such column. Columns: %s"
                                % (field, mapping[field], ", ".join(sorted(cols.values()))))
            pick[field] = cols[want]
            continue
        for n in names:
            if n in cols:
                pick[field] = cols[n]
                break
    for need in ("order_id", "date"):
        if need not in pick:
            raise ShipError("no %s column found. Use --map %s=<column>. Columns: %s"
                            % (need, need, ", ".join(sorted(cols.values()))))
    out = []
    for r in raw_rows:
        oid = (r.get(pick["order_id"]) or "").strip().lstrip("#")
        if not oid:
            continue
        day = _day((r.get(pick["date"]) or "").strip())
        row = dict((k, "") for k in HEADER)
        row.update(order_id=oid, date=day.isoformat() if day else "", status="paid")
        if "email" in pick:
            row["email_hash"] = email_hash(r.get(pick["email"]))
        for f in ("items", "qty", "total", "supplier_ref", "tracking", "carrier"):
            if f in pick:
                row[f] = (r.get(pick[f]) or "").strip().replace("$", "")
        if row["tracking"]:
            row["status"] = "shipped"
        out.append(row)
    return out


def merge(existing, new):
    """Add orders whose id is not there yet. Returns (rows, added_ids)."""
    have = set(r["order_id"] for r in existing)
    rows = list(existing)
    added = []
    for r in new:
        if r["order_id"] in have:
            continue
        have.add(r["order_id"])
        rows.append(r)
        added.append(r["order_id"])
    return rows, added


# ---------------------------------------------------------------- state of each order

def state(row):
    s = (row.get("status") or "").lower()
    if s in ("refunded", "cancelled"):
        return s
    if row.get("delivered_on"):
        return "delivered"
    if row.get("shipped_on") or row.get("tracking"):
        return "shipped"
    return "paid"


def late_orders(config, orders, today):
    """Each late order with why, how many days and what to do. Oldest first."""
    r = rules(config)
    t = _today(today)
    out = []
    for o in orders:
        st = state(o)
        if st in ("delivered", "refunded", "cancelled"):
            continue
        paid = _day(o.get("date"))
        if not paid:
            continue
        age = (t - paid).days
        why = []
        action = ""
        if st == "paid":
            if age > FTC_DAYS:
                why.append("not shipped %d days after payment: past the 30 days the FTC mail order rule allows "
                           "when no time was stated" % age)
                action = "ask the customer to agree to the delay or refund them now (ecom-support drafts it)"
            elif age > r["lead"]:
                why.append("not shipped after %d days; the supplier's lead time is %d" % (age, r["lead"]))
                action = "chase the supplier for a ship date and tracking"
        else:
            shipped = _day(o.get("shipped_on"))
            if shipped and (t - shipped).days > r["slow"]:
                why.append("in transit %d days, longer than the slowest %d" % ((t - shipped).days, r["slow"]))
                action = "check the tracking with %s; open a trace if it has not moved" % (o.get("carrier") or "the carrier")
            if age > r["late_after"]:
                why.append("not delivered %d days after payment (late after %d)" % (age, r["late_after"]))
                action = action or "check the tracking and send the customer an update (ecom-support drafts it)"
        if why:
            out.append({"order_id": o["order_id"], "status": st, "age_days": age, "why": why, "action": action,
                        "tracking": o.get("tracking", ""), "carrier": o.get("carrier", "")})
    out.sort(key=lambda x: -x["age_days"])
    return out


def summary(config, orders, today):
    counts = dict((s, 0) for s in STATUSES)
    carriers = {}
    for o in orders:
        st = state(o)
        counts[st] = counts.get(st, 0) + 1
        if st in ("shipped", "delivered"):
            c = o.get("carrier") or "unknown"
            carriers[c] = carriers.get(c, 0) + 1
    days = delivery_days(orders)
    return {"orders": len(orders), "by_status": counts, "by_carrier": carriers,
            "late": len(late_orders(config, orders, today)),
            "delivered_days_median": _pct(days, 50), "delivered_days_p90": _pct(days, 90)}


def delivery_days(orders):
    out = []
    for o in orders:
        a, b = _day(o.get("date")), _day(o.get("delivered_on"))
        if a and b and b >= a:
            out.append((b - a).days)
    return sorted(out)


def _pct(values, p):
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    v = sorted(values)
    k = max(1, int(math.ceil(p / 100.0 * len(v))))
    return v[k - 1]


def promise(config, orders=None, min_delivered=10):
    """The delivery text, plus a check against delivered orders when there are enough."""
    r = rules(config)
    lo, hi = r["lead"] + r["fast"], r["lead"] + r["slow"]
    text = ("Ships within %d days. Delivery takes %d to %d days after that, so most orders arrive %d to %d days "
            "after you order. You get a tracking link when it ships." % (r["lead"], r["fast"], r["slow"], lo, hi))
    res = {"text": text, "arrive_min": lo, "arrive_max": hi, "checked_against": 0, "ok": True, "note": ""}
    days = delivery_days(orders or [])
    res["checked_against"] = len(days)
    if len(days) < min_delivered:
        res["note"] = ("Based on your config only: %d delivered order%s so far, the check against real deliveries "
                       "starts at %d." % (len(days), "" if len(days) == 1 else "s", min_delivered))
        return res
    p90 = _pct(days, 90)
    res["p90_days"] = p90
    if p90 > hi:
        res["ok"] = False
        res["note"] = ("Your promise says up to %d days, but the slowest 10%% of your %d delivered orders took %d days "
                       "or more. Promise %d to %d days, or fix the supply chain first." % (hi, len(days), p90, lo, p90))
        res["honest_text"] = text.replace("%d to %d days after you order" % (lo, hi),
                                          "%d to %d days after you order" % (lo, p90))
    else:
        res["note"] = "9 in 10 of your %d delivered orders arrived within %d days: the promise holds." % (len(days), p90)
    return res


# ---------------------------------------------------------------- CLI

def _common(p):
    p.add_argument("--dir", default="store", help="the data folder (default store)")
    p.add_argument("--today", help="YYYY-MM-DD (default: today)")
    p.add_argument("--json", action="store_true")


def _note(cfg):
    if not cfg.get("_path"):
        print("No store/config.json yet: using the default shipping rules.", file=sys.stderr)
    elif cfg["_defaults_used"]:
        print("Defaults used for: %s" % ", ".join(cfg["_defaults_used"]), file=sys.stderr)


def _find(rows, oid):
    oid = str(oid).lstrip("#")
    for r in rows:
        if r["order_id"] == oid:
            return r
    raise ShipError("no order %s in orders.csv" % oid)


def cmd_import(a):
    with open(a.file, encoding="utf-8-sig", newline="") as fh:
        raw = list(csv.DictReader(fh))
    new = normalise(raw, parse_map(a.map))
    path = os.path.join(a.dir, "orders.csv")
    rows, added = merge(read_orders(path), new)
    write_orders(path, rows)
    if a.json:
        print(json.dumps({"added": added, "orders": len(rows)}, indent=2))
    else:
        print("Imported %d new order%s (%d already there). orders.csv now has %d. Emails are stored as hashes only."
              % (len(added), "" if len(added) == 1 else "s", len(new) - len(added), len(rows)))
    return 0


def cmd_track(a):
    path = os.path.join(a.dir, "orders.csv")
    rows = read_orders(path)
    o = _find(rows, a.order)
    o.update(tracking=a.tracking, carrier=a.carrier or o.get("carrier", ""),
             shipped_on=_today(a.shipped_on or a.today).isoformat(), status="shipped")
    write_orders(path, rows)
    print(json.dumps(o, indent=2) if a.json else "Order %s: shipped %s with %s, tracking %s."
          % (o["order_id"], o["shipped_on"], o["carrier"] or "carrier ?", o["tracking"]))
    return 0


def cmd_delivered(a):
    path = os.path.join(a.dir, "orders.csv")
    rows = read_orders(path)
    o = _find(rows, a.order)
    o.update(delivered_on=_today(a.on or a.today).isoformat(), status="delivered")
    write_orders(path, rows)
    print(json.dumps(o, indent=2) if a.json else "Order %s: delivered %s." % (o["order_id"], o["delivered_on"]))
    return 0


def cmd_late(a):
    cfg = load_config(a.dir)
    orders = read_orders(os.path.join(a.dir, "orders.csv"))
    late = late_orders(cfg, orders, a.today)
    if a.json:
        print(json.dumps({"late": late, "orders": len(orders)}, indent=2))
    elif not orders:
        print("No orders in store/orders.csv yet. Nothing can be late.")
    elif not late:
        print("Nothing late: %d order%s checked." % (len(orders), "" if len(orders) == 1 else "s"))
    else:
        print("%d late order%s of %d:" % (len(late), "" if len(late) == 1 else "s", len(orders)))
        for x in late:
            print("  %s  %s, %d days" % (x["order_id"], x["status"], x["age_days"]))
            for w in x["why"]:
                print("      - " + w)
            print("      next: " + x["action"])
        print("Customers are only contacted after your yes (ecom-support drafts the message).")
    _note(cfg)
    return 0


def cmd_status(a):
    cfg = load_config(a.dir)
    orders = read_orders(os.path.join(a.dir, "orders.csv"))
    s = summary(cfg, orders, a.today)
    if a.json:
        print(json.dumps(s, indent=2))
        return 0
    if not orders:
        print("No orders in store/orders.csv yet.")
        return 0
    b = s["by_status"]
    print("%d orders: %d paid, not shipped; %d shipped; %d delivered; %d refunded; %d cancelled. %d late."
          % (s["orders"], b["paid"], b["shipped"], b["delivered"], b["refunded"], b["cancelled"], s["late"]))
    if s["by_carrier"]:
        print("By carrier: " + ", ".join("%s %d" % kv for kv in sorted(s["by_carrier"].items())))
    if s["delivered_days_median"] is not None:
        print("Order to door: median %d days, 9 in 10 within %d." % (s["delivered_days_median"],
                                                                     s["delivered_days_p90"]))
    _note(cfg)
    return 0


def cmd_promise(a):
    cfg = load_config(a.dir)
    res = promise(cfg, read_orders(os.path.join(a.dir, "orders.csv")))
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        print(res.get("honest_text") or res["text"])
        print("(" + res["note"] + ")")
    _note(cfg)
    return 0 if res["ok"] else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Shipper (ecom-ship): ships every order.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("import", help="merge an order export CSV into store/orders.csv")
    _common(p)
    p.add_argument("file")
    p.add_argument("--map", help='column names, e.g. "order_id=Order,date=Paid at"')
    p = sub.add_parser("track", help="record that an order shipped")
    _common(p)
    p.add_argument("order")
    p.add_argument("--tracking", required=True)
    p.add_argument("--carrier")
    p.add_argument("--shipped-on")
    p = sub.add_parser("delivered", help="record that an order arrived")
    _common(p)
    p.add_argument("order")
    p.add_argument("--on")
    for name, h in (("late", "orders past their promise"), ("status", "counts by status and carrier"),
                    ("promise", "the delivery text the site can show (exit 1 if real deliveries break it)")):
        p = sub.add_parser(name, help=h)
        _common(p)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"import": cmd_import, "track": cmd_track, "delivered": cmd_delivered, "late": cmd_late,
                "status": cmd_status, "promise": cmd_promise}[a.cmd](a)
    except (ShipError, OSError) as e:
        print("ship.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
