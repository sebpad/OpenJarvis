#!/usr/bin/env python3
"""Growth Analyst for ecom-skill: reads your own PostHog numbers, finds the leak, reads the test.
Standard library only. It never calls PostHog itself: Claude does that through the PostHog MCP
and saves what PostHog returned to a file, and this tool does the arithmetic on that file.

    python3 growth.py funnel store/growth/posthog-funnel.json          # worst step + what to ask replays
    python3 growth.py experiment store/growth/posthog-experiment.json  # who wins, on conversion and money
    python3 growth.py experiment --name "Product page v2" \\
        --variant control:4200:210:12348 --variant free-shipping:4200:273:17248
    python3 growth.py propose --title "Show free shipping on the product page" --why "..." --change "..."
    python3 growth.py approve CH-001 --yes "yes, ship it"                # records the yes word for word
    python3 growth.py reject CH-001 --note "not now"
    python3 growth.py done CH-001 --ref "<link to the PostHog experiment or flag>"
    python3 growth.py changes                                           # the list, with approval state
    python3 growth.py daily                                             # one line for today

Every command takes --dir (the data folder, default store), --json and --today YYYY-MM-DD.
Files: store/growth/funnel-YYYY-MM-DD.json, experiments.json, changes.json, daily.md.

funnel reads the "results" of a PostHog FunnelsQuery (what the MCP's query-funnel returns): one
object per step with name, custom_name, order, count, average_conversion_time and
median_conversion_time (seconds, from the step before). A breakdown (a list of lists) is read as
one funnel per breakdown value. For each step it gives the users lost, the drop rate and a 95%
range for it (Wilson). The worst step is the highest drop rate among steps at least
min_step_users (default 30) people reached; when its range overlaps the runner-up's, both are
"too close to call". Fewer than min_funnel_users (default 100) entering: no worst step, it says
how many more are needed. The steps must only go down; if they do not, the file is not a funnel
(different date ranges or events) and it stops.

experiment reads, per variant, visitors (exposures), orders (conversions) and revenue. Accepted:
  - PostHog's ExperimentQueryResponse per metric (baseline + variant_results, each with key,
    number_of_samples, sum, sum_squares), saved as {"name": ..., "conversion": <response>,
    "revenue": <response>}. For a conversion (funnel) metric sum is the conversions; for a revenue
    (mean) metric sum is the revenue and sum_squares the sum of each visitor's revenue squared.
    If PostHog's own chance_to_win is in the file it is shown next to ours.
  - {"name": ..., "variants": [{"key", "visitors", "orders", "revenue", "revenue_sum_squares"}]}
  - --variant key:visitors:orders:revenue on the command line. The first variant is control.
Conversion: each variant's rate gets a Beta(1 + orders, 1 + visitors - orders) posterior (a flat
prior), and a seeded Monte Carlo (random.Random(seed), --draws, default 20000) counts how often
each variant is the best and how often it beats control. Revenue per visitor: with sum_squares,
a normal posterior for the mean revenue per visitor (mean, standard error); without it, the
conversion draw times the observed average order value (order value treated as fixed, and said).
PostHog's own Bayesian engine uses a normal approximation of the relative difference
(https://posthog.com/docs/experiments/statistics-bayesian, checked 2026-12-06), so its numbers
can differ a little from these; in PostHog's UI, PostHog's are the ones shown.
The verdict uses the "growth" section of store/config.json:
  win_probability           chance of being best needed to call a winner (default 0.95)
  min_visitors_per_variant  no verdict before every variant has this many (default 500)
  primary_metric            "revenue_per_visitor" (default) or "conversion"

propose / approve / reject / done keep store/growth/changes.json. A change is "proposed" until
the store owner's yes is recorded word for word with approve; approve refuses anything that is
not a clear yes. This tool changes nothing on the site or in PostHog. After the yes, Claude makes
that one change (a flag, an experiment, a page edit) and records it with done.

daily appends one line for --today to store/growth/daily.md from the newest funnel snapshot,
the experiments and the changes. No data: it says so and makes no finding.
"""

import argparse
import copy
import datetime
import glob
import json
import math
import os
import random
import re
import sys

DEFAULTS = {"growth": {"posthog_project": "", "posthog_host": "https://us.posthog.com",
                       "min_visitors_per_variant": 500, "win_probability": 0.95,
                       "primary_metric": "revenue_per_visitor", "min_funnel_users": 100,
                       "min_step_users": 30}}
Z = 1.96
DRAWS = 20000
SEED = 2026
POSTHOG_MIN_EXPOSURES = 50   # PostHog's own floor per variant, statistics-bayesian docs


class GrowthError(ValueError):
    pass


# ---------------------------------------------------------------- config and files

def load_config(data_dir):
    cfg = copy.deepcopy(DEFAULTS)
    path = os.path.join(data_dir or ".", "config.json")
    user = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                user = json.load(fh)
        except ValueError as e:
            raise GrowthError("%s is not valid JSON: %s" % (path, e))
    for key, value in (user or {}).items():
        if key in cfg and isinstance(cfg[key], dict) and isinstance(value, dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    given = user.get("growth") if isinstance(user.get("growth"), dict) else {}
    cfg["_defaults_used"] = ["growth.%s" % k for k in DEFAULTS["growth"] if k not in given]
    cfg["_path"] = path if os.path.exists(path) else ""
    return cfg


def settings(config):
    g = copy.deepcopy(DEFAULTS["growth"])
    g.update((config or {}).get("growth") or {})
    return g


def _day(x):
    if x is None or x == "":
        return datetime.date.today()
    if isinstance(x, datetime.date):
        return x
    try:
        return datetime.datetime.strptime(str(x)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise GrowthError("dates are YYYY-MM-DD, got %r" % (x,))


def read_json(path, default=None):
    if not os.path.exists(path):
        return copy.deepcopy(default)
    with open(path, encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except ValueError as e:
            raise GrowthError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(path + ".tmp", path)


def gdir(data_dir):
    return os.path.join(data_dir, "growth")


# ---------------------------------------------------------------- funnel

def wilson(k, n, z=Z):
    """95% interval for a rate of k out of n, as fractions."""
    if n <= 0:
        return (0.0, 1.0)
    p = k / float(n)
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def funnel_steps(payload):
    """PostHog FunnelsQuery JSON -> list of funnels, each {"breakdown", "steps": [{name, count, ...}]}."""
    data = payload
    if isinstance(data, dict):
        for k in ("results", "result"):
            if k in data:
                data = data[k]
                break
        else:
            raise GrowthError("no 'results' in the funnel file. Save what query-funnel returned.")
    if not isinstance(data, list) or not data:
        raise GrowthError("the funnel has no steps. No data, no findings.")
    groups = data if isinstance(data[0], list) else [data]
    out = []
    for g in groups:
        steps = []
        for i, s in enumerate(sorted(g, key=lambda x: x.get("order", 0))):
            if "count" not in s:
                raise GrowthError("step %d has no 'count'" % i)
            name = s.get("custom_name") or s.get("name") or s.get("action_id") or "step %d" % (i + 1)
            steps.append({"name": str(name), "count": int(s["count"]),
                          "median_seconds": s.get("median_conversion_time"),
                          "average_seconds": s.get("average_conversion_time")})
        bd = g[0].get("breakdown_value", g[0].get("breakdown")) if g else None
        out.append({"breakdown": bd, "steps": steps})
    return out


def hints(from_step, to_step):
    """Questions to take to the session replays for this drop. Questions, not findings."""
    low = (from_step + " " + to_step).lower()
    qs = []
    if "checkout" in low or "purchase" in low or "payment" in low or "order" in low:
        qs += ["What is on screen when they leave: the shipping cost, the total, the payment form?",
               "Does the total at checkout differ from the price on the product page?",
               "Do the payment options they expect show up on their device?"]
    elif "cart" in low or "bag" in low:
        qs += ["Do they open the cart and leave? What does the cart show them (price, shipping, bundle)?",
               "Is there a surprise between the product page and the cart?"]
    elif "product" in low or "view" in low or "landing" in low or "page" in low:
        qs += ["Do they scroll to the price and the add-to-cart button, or leave above it?",
               "How long does the page take to show on a phone?",
               "What do they look at last: photos, reviews, shipping, FAQ?"]
    qs += ["Are there rage clicks or errors on this step?",
           "What do the people who did continue do differently?"]
    return qs


def analyse_funnel(steps, min_funnel_users=100, min_step_users=30):
    if len(steps) < 2:
        raise GrowthError("a funnel needs at least two steps")
    for a, b in zip(steps, steps[1:]):
        if b["count"] > a["count"]:
            raise GrowthError("'%s' has %d people, more than '%s' before it (%d). That is not a funnel: check "
                              "the date range and that the steps are in order." % (b["name"], b["count"],
                                                                                  a["name"], a["count"]))
    top, last = steps[0]["count"], steps[-1]["count"]
    res = {"entered": top, "completed": last, "first_step": steps[0]["name"], "last_step": steps[-1]["name"],
           "overall_pct": round(100.0 * last / top, 2) if top else 0.0, "enough": top >= min_funnel_users,
           "min_funnel_users": min_funnel_users, "drops": [], "worst": None, "too_close": []}
    for a, b in zip(steps, steps[1:]):
        lost = a["count"] - b["count"]
        lo, hi = wilson(lost, a["count"])
        res["drops"].append({"from": a["name"], "to": b["name"], "reached": a["count"], "continued": b["count"],
                             "lost": lost, "drop_pct": round(100.0 * lost / a["count"], 1) if a["count"] else 0.0,
                             "range_pct": [round(100 * lo, 1), round(100 * hi, 1)],
                             "thin": a["count"] < min_step_users, "median_seconds": b.get("median_seconds")})
    if not res["enough"]:
        res["short_by"] = min_funnel_users - top
        return res
    ranked = sorted([d for d in res["drops"] if not d["thin"]], key=lambda d: -d["drop_pct"])
    if not ranked:
        return res
    worst = ranked[0]
    res["worst"] = worst
    for d in ranked[1:]:
        if d["range_pct"][1] >= worst["range_pct"][0]:
            res["too_close"].append(d)
    res["questions"] = hints(worst["from"], worst["to"])
    return res


def funnel_report(res, breakdown=None):
    head = "Funnel%s: %s %s -> %s %s (%s%% all the way)" % (
        (" [%s]" % breakdown) if breakdown not in (None, "", []) else "", "{:,}".format(res["entered"]),
        res["first_step"], "{:,}".format(res["completed"]), res["last_step"], _f(res["overall_pct"]))
    lines = [head]
    for d in res["drops"]:
        lines.append("  %-38s %7s -> %-7s lost %-7s %5s%% drop (95%%: %s-%s%%)%s" % (
            (d["from"] + " -> " + d["to"])[:38], "{:,}".format(d["reached"]), "{:,}".format(d["continued"]),
            "{:,}".format(d["lost"]), _f(d["drop_pct"]), _f(d["range_pct"][0]), _f(d["range_pct"][1]),
            "  thin" if d["thin"] else ""))
    if not res["enough"]:
        lines.append("Not enough data: %d people entered, ranking needs %d. No worst step yet: %d more to go."
                     % (res["entered"], res["min_funnel_users"], res["short_by"]))
        return "\n".join(lines)
    w = res["worst"]
    if not w:
        lines.append("Every step is thin (under the minimum people). No worst step yet.")
        return "\n".join(lines)
    lines.append("Worst step: %s -> %s, %s%% leave (%s people)." % (w["from"], w["to"], _f(w["drop_pct"]),
                                                                    "{:,}".format(w["lost"])))
    for d in res["too_close"]:
        lines.append("  too close to call with %s -> %s (%s%%)" % (d["from"], d["to"], _f(d["drop_pct"])))
    lines.append("This says where they leave, not why. Take these to the replays of people who left there:")
    for q in res["questions"]:
        lines.append("  - " + q)
    return "\n".join(lines)


def save_funnel(data_dir, today, source, funnels):
    path = os.path.join(gdir(data_dir), "funnel-%s.json" % _day(today).isoformat())
    write_json(path, {"date": _day(today).isoformat(), "source": source, "funnels": funnels})
    return path


# ---------------------------------------------------------------- experiment

def _num(x, default=None):
    if x is None or x == "":
        return default
    try:
        return float(str(x).replace("$", "").replace(",", ""))
    except ValueError:
        return default


def variants_from(payload):
    """Any accepted experiment shape -> (name, [variant dict]); control first."""
    if not isinstance(payload, dict):
        raise GrowthError("the experiment file must be a JSON object")
    name = payload.get("name") or payload.get("experiment") or "experiment"
    if isinstance(payload.get("variants"), list):
        out = []
        for v in payload["variants"]:
            out.append({"key": str(v["key"]), "visitors": int(v["visitors"]), "orders": int(v["orders"]),
                        "revenue": _num(v.get("revenue")), "revenue_ss": _num(v.get("revenue_sum_squares")),
                        "posthog_conversion": None, "posthog_revenue": None})
        return name, out
    conv = payload.get("conversion")
    if conv is None and "baseline" in payload:
        conv = payload
    if not isinstance(conv, dict) or "baseline" not in conv:
        raise GrowthError("no variants found: give 'variants', or PostHog results under 'conversion' "
                          "(baseline + variant_results)")
    rev = payload.get("revenue") if isinstance(payload.get("revenue"), dict) else None
    rows = [conv["baseline"]] + list(conv.get("variant_results") or [])
    rev_rows = {}
    if rev:
        for r in [rev["baseline"]] + list(rev.get("variant_results") or []):
            rev_rows[r["key"]] = r
    out = []
    for r in rows:
        rr = rev_rows.get(r["key"], {})
        out.append({"key": str(r["key"]), "visitors": int(r["number_of_samples"]), "orders": int(round(r["sum"])),
                    "revenue": _num(rr.get("sum")), "revenue_ss": _num(rr.get("sum_squares")),
                    "posthog_conversion": r.get("chance_to_win"), "posthog_revenue": rr.get("chance_to_win")})
    return name, out


def parse_variant(text):
    parts = text.split(":")
    if len(parts) not in (3, 4):
        raise GrowthError("--variant is key:visitors:orders[:revenue], got %r" % text)
    try:
        v = {"key": parts[0], "visitors": int(parts[1]), "orders": int(parts[2]),
             "revenue": float(parts[3]) if len(parts) == 4 and parts[3] != "" else None}
    except ValueError:
        raise GrowthError("--variant numbers must be numbers, got %r" % text)
    v.update(revenue_ss=None, posthog_conversion=None, posthog_revenue=None)
    return v


def readout(name, variants, config=None, seed=SEED, draws=DRAWS):
    """Pure function. Bayesian readout by seeded Monte Carlo. variants[0] is control."""
    g = settings(config)
    if len(variants) < 2:
        raise GrowthError("an experiment needs a control and at least one variant")
    keys = [v["key"] for v in variants]
    if len(set(keys)) != len(keys):
        raise GrowthError("variant keys must be different")
    for v in variants:
        if v["visitors"] < 0 or v["orders"] < 0 or v["orders"] > v["visitors"]:
            raise GrowthError("%s: orders must be between 0 and visitors" % v["key"])
    rng = random.Random(seed)
    has_rev = all(v.get("revenue") is not None for v in variants)
    n = len(variants)
    best_c, best_r = [0] * n, [0] * n
    beats_c, beats_r = [0] * n, [0] * n
    lifts = [[] for _ in range(n)]
    aov = [(v["revenue"] / v["orders"]) if has_rev and v["orders"] else 0.0 for v in variants]
    rev_model = "none"
    if has_rev:
        rev_model = "normal" if all(v.get("revenue_ss") is not None and v["visitors"] > 1 for v in variants) \
            else "conversion x average order value"
    for _ in range(draws):
        p = [rng.betavariate(1 + v["orders"], 1 + v["visitors"] - v["orders"]) for v in variants]
        m = max(p)
        best_c[p.index(m)] += 1
        for i in range(1, n):
            if p[i] > p[0]:
                beats_c[i] += 1
        if has_rev:
            if rev_model == "normal":
                r = []
                for v in variants:
                    mean = v["revenue"] / v["visitors"]
                    var = max(0.0, (v["revenue_ss"] - v["revenue"] ** 2 / v["visitors"]) / (v["visitors"] - 1))
                    r.append(rng.gauss(mean, math.sqrt(var / v["visitors"])))
            else:
                r = [p[i] * aov[i] for i in range(n)]
            mr = max(r)
            best_r[r.index(mr)] += 1
            for i in range(1, n):
                if r[i] > r[0]:
                    beats_r[i] += 1
                if r[0] > 0:
                    lifts[i].append(r[i] / r[0] - 1.0)
    rows = []
    c0 = variants[0]
    rate0 = c0["orders"] / float(c0["visitors"]) if c0["visitors"] else 0.0
    rpv0 = (c0["revenue"] / c0["visitors"]) if has_rev and c0["visitors"] else 0.0
    for i, v in enumerate(variants):
        rate = v["orders"] / float(v["visitors"]) if v["visitors"] else 0.0
        row = {"key": v["key"], "visitors": v["visitors"], "orders": v["orders"],
               "conversion_pct": round(100 * rate, 2),
               "conversion_lift_pct": round(100 * (rate / rate0 - 1), 1) if i and rate0 else None,
               "p_best_conversion": round(best_c[i] / float(draws), 4),
               "p_beats_control_conversion": round(beats_c[i] / float(draws), 4) if i else None,
               "posthog_chance_to_win_conversion": v.get("posthog_conversion")}
        if has_rev:
            rpv = v["revenue"] / v["visitors"] if v["visitors"] else 0.0
            row.update(revenue=round(v["revenue"], 2), revenue_per_visitor=round(rpv, 2),
                       average_order_value=round(aov[i], 2),
                       rpv_lift_pct=round(100 * (rpv / rpv0 - 1), 1) if i and rpv0 else None,
                       p_best_revenue=round(best_r[i] / float(draws), 4),
                       p_beats_control_revenue=round(beats_r[i] / float(draws), 4) if i else None,
                       rpv_lift_interval_pct=_interval(lifts[i]) if i else None,
                       posthog_chance_to_win_revenue=v.get("posthog_revenue"))
        rows.append(row)
    primary = g.get("primary_metric", "revenue_per_visitor")
    if primary not in ("revenue_per_visitor", "conversion"):
        primary = "revenue_per_visitor"
    if primary == "revenue_per_visitor" and not has_rev:
        primary = "conversion"
    pkey = "p_best_revenue" if primary == "revenue_per_visitor" else "p_best_conversion"
    need = int(g.get("min_visitors_per_variant", 500))
    threshold = float(g.get("win_probability", 0.95))
    leader = max(rows, key=lambda r: r[pkey])
    short = [(r["key"], need - r["visitors"]) for r in rows if r["visitors"] < need]
    notes = []
    if short:
        verdict = "keep running"
        why = "Not enough visitors yet: " + ", ".join("%s needs %d more" % s for s in short) + \
              " (min_visitors_per_variant %d)" % need
    elif leader[pkey] >= threshold and leader["key"] != rows[0]["key"]:
        verdict = "winner"
        why = "%s is best on %s in %s of draws (needs %s)" % (
            leader["key"], primary.replace("_", " "), _pct(leader[pkey]), _pct(threshold))
        if primary == "revenue_per_visitor" and leader.get("p_beats_control_conversion") is not None \
                and leader["p_beats_control_conversion"] < 1 - threshold:
            notes.append("%s makes more per visitor but converts fewer visitors: check that is what you want."
                         % leader["key"])
    elif leader[pkey] >= threshold:
        verdict = "control wins"
        why = "Control is best on %s in %s of draws: keep the current version" % (
            primary.replace("_", " "), _pct(leader[pkey]))
    else:
        verdict = "no clear winner"
        why = "the leader, %s, is best in %s of draws; a winner needs %s. Keep running or call it a tie" % (
            leader["key"], _pct(leader[pkey]), _pct(threshold))
    if any(r["visitors"] < POSTHOG_MIN_EXPOSURES for r in rows):
        notes.append("PostHog itself shows no result before %d exposures per variant." % POSTHOG_MIN_EXPOSURES)
    if has_rev and rev_model != "normal":
        notes.append("Revenue per visitor treats each variant's average order value as fixed (no sum_squares "
                     "in the data), so its uncertainty is understated.")
    return {"name": name, "variants": rows, "primary_metric": primary, "verdict": verdict, "why": why,
            "leader": leader["key"], "win_probability": threshold, "min_visitors_per_variant": need,
            "draws": draws, "seed": seed, "revenue_model": rev_model, "notes": notes}


def _interval(xs):
    if not xs:
        return None
    s = sorted(xs)
    lo = s[int(0.025 * (len(s) - 1))]
    hi = s[int(0.975 * (len(s) - 1))]
    return [round(100 * lo, 1), round(100 * hi, 1)]


def _pct(x):
    """A share as a percent. Monte Carlo cannot show certainty, so the ends read >99.9% and <0.1%."""
    x = float(x)
    if 0 < x < 1 or x in (0.0, 1.0):
        if x >= 0.9995:
            return ">99.9%"
        if x < 0.0005:
            return "<0.1%"
    return "%s%%" % _f(round(100.0 * x, 1))


def _f(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x).rstrip("0").rstrip(".")


def experiment_report(r):
    lines = ["Experiment: %s  (%d draws, seed %d)" % (r["name"], r["draws"], r["seed"])]
    rev = "revenue_per_visitor" in r["variants"][0]
    lines.append("  %-16s %9s %7s %8s %9s %10s %10s" % ("variant", "visitors", "orders", "conv", "rev/visit",
                                                        "best on $" if rev else "", "best conv"))
    for v in r["variants"]:
        lines.append("  %-16s %9s %7s %7s%% %9s %10s %10s" % (
            v["key"][:16], "{:,}".format(v["visitors"]), "{:,}".format(v["orders"]), _f(v["conversion_pct"]),
            ("$%.2f" % v["revenue_per_visitor"]) if rev else "", _pct(v["p_best_revenue"]) if rev else "",
            _pct(v["p_best_conversion"])))
    for v in r["variants"][1:]:
        bits = ["conversion %+.1f%%" % v["conversion_lift_pct"] if v["conversion_lift_pct"] is not None else ""]
        if rev and v.get("rpv_lift_pct") is not None:
            iv = v.get("rpv_lift_interval_pct")
            bits.append("revenue per visitor %+.1f%%%s" % (v["rpv_lift_pct"],
                                                            " (95%%: %+.1f%% to %+.1f%%)" % tuple(iv) if iv else ""))
            bits.append("beats control on revenue in %s" % _pct(v["p_beats_control_revenue"]))
        if v.get("posthog_chance_to_win_conversion") is not None:
            bits.append("PostHog's chance to win (conversion) %s" % _pct(v["posthog_chance_to_win_conversion"]))
        lines.append("  %s vs %s: %s" % (v["key"], r["variants"][0]["key"], ", ".join(b for b in bits if b)))
    lines.append("Verdict: %s. %s." % (r["verdict"].upper(), r["why"]))
    for n in r["notes"]:
        lines.append("  note: " + n)
    if r["verdict"] == "winner":
        lines.append("Nothing is shipped yet. Propose it (growth.py propose) and ship only after the owner's yes.")
    return "\n".join(lines)


def save_experiment(data_dir, today, r):
    path = os.path.join(gdir(data_dir), "experiments.json")
    data = read_json(path, {"experiments": []})
    rec = dict(r, read_on=_day(today).isoformat())
    data["experiments"] = [e for e in data["experiments"] if e.get("name") != r["name"]] + [rec]
    write_json(path, data)
    return path


# ---------------------------------------------------------------- changes and the yes

NEGATIVE = ("no", "nope", "not", "don't", "dont", "do not", "wait", "stop", "hold", "never", "hold off",
            "not yet", "later")
AFFIRM = ("yes", "yep", "yeah", "yup", "approve", "approved", "go ahead", "do it", "ship it", "ok", "okay",
          "sure", "confirmed", "confirm", "go", "launch it", "roll it out")


def is_yes(text):
    """A clear yes with no no in it."""
    low = " ".join(str(text or "").lower().replace("’", "'").split())
    if not low:
        return False
    for n in NEGATIVE:
        if re.search(r"(?<![a-z'])" + re.escape(n) + r"(?![a-z'])", low):
            return False
    return any(re.search(r"(?<![a-z])" + re.escape(a) + r"(?![a-z])", low) for a in AFFIRM)


def changes_path(data_dir):
    return os.path.join(gdir(data_dir), "changes.json")


def propose(data, title, why, change, today, evidence="", experiment=""):
    if not (title and why and change):
        raise GrowthError("a proposal needs --title, --why (the evidence) and --change (exactly what changes)")
    n = len(data["changes"]) + 1
    rec = {"id": "CH-%03d" % n, "proposed": _day(today).isoformat(), "title": title, "why": why,
           "change": change, "evidence": evidence, "experiment": experiment, "status": "proposed",
           "yes": "", "approved_on": "", "note": "", "ref": "", "done_on": ""}
    data["changes"].append(rec)
    return rec


def _get(data, cid):
    for c in data["changes"]:
        if c["id"] == cid:
            return c
    raise GrowthError("no change %s in changes.json" % cid)


def approve(data, cid, yes_text, today):
    c = _get(data, cid)
    if c["status"] != "proposed":
        raise GrowthError("%s is %s, not proposed" % (cid, c["status"]))
    if not is_yes(yes_text):
        raise GrowthError("that is not a clear yes: %r. Nothing recorded; %s stays proposed." % (yes_text, cid))
    c.update(status="approved", yes=yes_text, approved_on=_day(today).isoformat())
    return c


def reject(data, cid, note, today):
    c = _get(data, cid)
    if c["status"] not in ("proposed", "approved"):
        raise GrowthError("%s is %s" % (cid, c["status"]))
    c.update(status="rejected", note=note or "", approved_on="")
    return c


def mark_done(data, cid, ref, today):
    c = _get(data, cid)
    if c["status"] != "approved":
        raise GrowthError("%s is %s: only an approved change can be done. Get the owner's yes first." % (cid, c["status"]))
    c.update(status="done", ref=ref or "", done_on=_day(today).isoformat())
    return c


# ---------------------------------------------------------------- daily

def latest_funnels(data_dir, today, n=2):
    """The newest n funnel snapshots on or before today, newest first."""
    files = sorted(glob.glob(os.path.join(gdir(data_dir), "funnel-*.json")))
    t = _day(today).isoformat()
    keep = [f for f in files if os.path.basename(f)[7:17] <= t]
    return [read_json(f) for f in reversed(keep[-n:])]


def daily_line(today, funnels, experiments, changes, config=None):
    g = settings(config)
    d = _day(today).isoformat()
    bits = []
    if funnels:
        f = funnels[0]
        a = analyse_funnel(f["funnels"][0]["steps"], int(g["min_funnel_users"]), int(g["min_step_users"]))
        s = "Funnel (%s): %s entered, %s completed (%s%%)" % (f["date"], "{:,}".format(a["entered"]),
                                                             "{:,}".format(a["completed"]), _f(a["overall_pct"]))
        if len(funnels) > 1:
            b = analyse_funnel(funnels[1]["funnels"][0]["steps"], 1, 1)
            s += ", was %s%% on %s" % (_f(b["overall_pct"]), funnels[1]["date"])
        if a["worst"]:
            s += "; worst step %s -> %s, %s%% leave" % (a["worst"]["from"], a["worst"]["to"],
                                                        _f(a["worst"]["drop_pct"]))
        elif not a["enough"]:
            s += "; too few people to rank steps"
        bits.append(s)
    for e in (experiments or {}).get("experiments", [])[-3:]:
        lead = [v for v in e["variants"] if v["key"] == e["leader"]]
        pk = "p_best_revenue" if e["primary_metric"] == "revenue_per_visitor" else "p_best_conversion"
        bits.append("Experiment '%s' (read %s): %s, %s leads at %s" % (e["name"], e.get("read_on", "?"), e["verdict"],
                                                                     e["leader"], _pct(lead[0][pk]) if lead else "?"))
    ch = (changes or {}).get("changes", [])
    if ch:
        waiting = sum(1 for c in ch if c["status"] == "proposed")
        bits.append("Changes: %d waiting for your yes, %d approved, %d done" % (
            waiting, sum(1 for c in ch if c["status"] == "approved"), sum(1 for c in ch if c["status"] == "done")))
    if not bits:
        return "%s  No PostHog data saved yet. No data, no findings." % d
    return "%s  %s." % (d, ". ".join(bits))


def write_daily(data_dir, line):
    path = os.path.join(gdir(data_dir), "daily.md")
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            lines = [l.rstrip("\n") for l in fh if l.strip()]
    day = line[:10]
    lines = [l for l in lines if not l.startswith(day)] + [line]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


# ---------------------------------------------------------------- CLI

def _common(p):
    p.add_argument("--dir", default="store", help="the data folder (default store)")
    p.add_argument("--today", help="YYYY-MM-DD (default: today)")
    p.add_argument("--json", action="store_true")


def _note(cfg):
    if not cfg.get("_path"):
        print("No store/config.json yet: using the default growth settings.", file=sys.stderr)
    elif cfg["_defaults_used"]:
        print("Defaults used for: %s" % ", ".join(cfg["_defaults_used"]), file=sys.stderr)


def cmd_funnel(a):
    cfg = load_config(a.dir)
    g = settings(cfg)
    funnels = funnel_steps(read_json(a.file))
    out = []
    for f in funnels:
        r = analyse_funnel(f["steps"], int(g["min_funnel_users"]), int(g["min_step_users"]))
        out.append(dict(f, analysis=r))
    path = save_funnel(a.dir, a.today, os.path.basename(a.file), out)
    if a.json:
        print(json.dumps({"saved": path, "funnels": out}, indent=2))
    else:
        for f in out:
            print(funnel_report(f["analysis"], f["breakdown"]))
        print("Saved %s." % path)
    _note(cfg)
    return 0


def cmd_experiment(a):
    cfg = load_config(a.dir)
    if a.file:
        name, variants = variants_from(read_json(a.file))
    elif a.variant:
        name, variants = a.name or "experiment", [parse_variant(v) for v in a.variant]
    else:
        raise GrowthError("give a results file or --variant key:visitors:orders:revenue (control first)")
    if a.name:
        name = a.name
    r = readout(name, variants, cfg, seed=a.seed, draws=a.draws)
    path = save_experiment(a.dir, a.today, r)
    if a.json:
        print(json.dumps(dict(r, saved=path), indent=2))
    else:
        print(experiment_report(r))
        print("Saved %s." % path)
    _note(cfg)
    return 0


def _changes_cmd(a, fn):
    path = changes_path(a.dir)
    data = read_json(path, {"changes": []})
    rec = fn(data)
    write_json(path, data)
    return rec


def cmd_propose(a):
    rec = _changes_cmd(a, lambda d: propose(d, a.title, a.why, a.change, a.today, a.evidence or "", a.experiment or ""))
    print(json.dumps(rec, indent=2) if a.json else
          "%s proposed: %s\n  change: %s\n  why: %s\nNothing has changed. It waits for the owner's yes: "
          "growth.py approve %s --yes \"<their exact words>\"" % (rec["id"], rec["title"], rec["change"], rec["why"],
                                                                 rec["id"]))
    return 0


def cmd_approve(a):
    rec = _changes_cmd(a, lambda d: approve(d, a.id, a.yes, a.today))
    print(json.dumps(rec, indent=2) if a.json else
          "%s approved on %s. Recorded yes: %r.\nMake exactly this change now, nothing more: %s"
          % (rec["id"], rec["approved_on"], rec["yes"], rec["change"]))
    return 0


def cmd_reject(a):
    rec = _changes_cmd(a, lambda d: reject(d, a.id, a.note, a.today))
    print(json.dumps(rec, indent=2) if a.json else "%s rejected. Nothing changes." % rec["id"])
    return 0


def cmd_done(a):
    rec = _changes_cmd(a, lambda d: mark_done(d, a.id, a.ref, a.today))
    print(json.dumps(rec, indent=2) if a.json else "%s done on %s%s." % (rec["id"], rec["done_on"],
                                                                        (": " + rec["ref"]) if rec["ref"] else ""))
    return 0


def cmd_changes(a):
    data = read_json(changes_path(a.dir), {"changes": []})
    if a.json:
        print(json.dumps(data, indent=2))
    elif not data["changes"]:
        print("No changes proposed yet.")
    else:
        for c in data["changes"]:
            print("%s  %-9s %s%s" % (c["id"], c["status"], c["title"], ("  (yes: %r, %s)" % (c["yes"], c["approved_on"]))
                                      if c["yes"] else ""))
    return 0


def cmd_daily(a):
    cfg = load_config(a.dir)
    line = daily_line(a.today, latest_funnels(a.dir, a.today), read_json(os.path.join(gdir(a.dir), "experiments.json")),
                      read_json(changes_path(a.dir)), cfg)
    path = write_daily(a.dir, line)
    print(json.dumps({"line": line, "saved": path}, indent=2) if a.json else line)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Growth Analyst (ecom-growth): your PostHog numbers, read honestly.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("funnel", help="worst step from a PostHog funnel result")
    _common(p)
    p.add_argument("file")
    p = sub.add_parser("experiment", help="Bayesian readout: conversion and revenue per visitor")
    _common(p)
    p.add_argument("file", nargs="?")
    p.add_argument("--name")
    p.add_argument("--variant", action="append", help="key:visitors:orders[:revenue], control first")
    p.add_argument("--seed", type=int, default=SEED)
    p.add_argument("--draws", type=int, default=DRAWS)
    p = sub.add_parser("propose", help="propose one change; it waits for a yes")
    _common(p)
    p.add_argument("--title", required=True)
    p.add_argument("--why", required=True, help="the evidence, with numbers and links")
    p.add_argument("--change", required=True, help="exactly what changes, where")
    p.add_argument("--evidence")
    p.add_argument("--experiment")
    p = sub.add_parser("approve", help="record the owner's yes, word for word")
    _common(p)
    p.add_argument("id")
    p.add_argument("--yes", required=True)
    p = sub.add_parser("reject", help="the owner said no")
    _common(p)
    p.add_argument("id")
    p.add_argument("--note")
    p = sub.add_parser("done", help="the approved change was made")
    _common(p)
    p.add_argument("id")
    p.add_argument("--ref", help="link to the flag, experiment or commit")
    for name, h in (("changes", "every change and its approval state"), ("daily", "one line for today")):
        p = sub.add_parser(name, help=h)
        _common(p)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"funnel": cmd_funnel, "experiment": cmd_experiment, "propose": cmd_propose, "approve": cmd_approve,
                "reject": cmd_reject, "done": cmd_done, "changes": cmd_changes, "daily": cmd_daily}[a.cmd](a)
    except (GrowthError, OSError, KeyError) as e:
        print("growth.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
