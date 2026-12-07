#!/usr/bin/env python3
"""Ad Maker for ecom-ads. Standard library only, no network.

Builds a hook bank for your product, turns one hook into a 9:16 short-video
script with a shot list, and lints ads and creator posts for missing
disclosure, claims you cannot prove, and lines copied from the stores you
studied. It never posts or runs an ad: you do that in your own ad account,
after you say yes.

    python3 ads.py hooks [--write]                         # -> store/ads/hooks.json
    python3 ads.py script --hook h3 [--seconds 15] [--creator "Sam"] [--paid]
    python3 ads.py lint --file caption.txt [--paid]        # or --text "...", or --script SLUG
    python3 ads.py approve SLUG --yes "yes, run ad SLUG"   # records your yes word for word
    add --dir DIR (data folder, default store), --json, --today YYYY-MM-DD

hooks
  Hook lines from templates (angles: demo, before-after, pov, how-to, gift,
  unboxing, question, explain, price, tested), filled from store/product.json.
  A hook with "needs" is only true if you did that thing (for example tested
  it for a week). Hooks from store/teardown/*.json are listed as "seen in
  your market": study the angle, never reuse the words (lint checks).
script
  9:16, 1080 x 1920, default 15 s (6-60). Beats scale with the length:
  hook 0-2 s (the product on screen in the first frame, text + voice),
  setup, demo (your bullets as close-ups), offer (only a real bundle from
  product.json), call to action. Writes store/ads/<slug>.json and .md with
  status "draft". With --paid / --creator the disclosure goes first: "Ad" on
  screen from 0 s and said out loud, "#ad" first in the caption.
lint (exit 2 on any ERROR)
  disclosure  paid, gifted or affiliate posts need a clear "Ad", "#ad",
              "Sponsored" or "Paid partnership" at the start of the caption,
              and in a video both on screen and spoken. "#sp", "#spon",
              "#collab", "#ambassador", "#thanks", "#partner" and "#gifted"
              alone are not enough. A "#ad" after other hashtags at the end
              is easy to miss: WARN.
              FTC, "Disclosures 101 for Social Media Influencers":
              https://www.ftc.gov/business-guidance/resources/disclosures-101-social-media-influencers
              FTC, "FTC's Endorsement Guides: What People Are Asking":
              https://www.ftc.gov/business-guidance/resources/ftcs-endorsement-guides-what-people-are-asking
              Endorsement Guides, 16 CFR Part 255:
              https://www.ecfr.gov/current/title-16/chapter-I/subchapter-B/part-255
  claims      everything ecom-copy's copy_lint.py checks (fake scarcity, fake
              reviews, fake was prices, health and safety claims), loaded
              from ../ecom-copy/ when it is there.
  copying     any run of 5+ words shared with a hook or text sample in
              store/teardown/*.json: ERROR. Another store's name: ERROR.
approve
  Refuses while lint has errors. The yes must be exactly
  "yes, run ad <slug>" (case and spaces aside); it is stored word for word
  with the date. Then you launch it yourself in your ad account.

Not legal advice. FTC pages checked 2026-12-06; platforms add their own
branded-content rules on top (use their paid-partnership label too).
"""

import argparse
import datetime
import glob
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
COPY_PATH = os.path.join(HERE, "..", "ecom-copy", "copy_lint.py")
SRC = {
    "disclose": "https://www.ftc.gov/business-guidance/resources/disclosures-101-social-media-influencers",
    "faq": "https://www.ftc.gov/business-guidance/resources/ftcs-endorsement-guides-what-people-are-asking",
    "guides": "https://www.ecfr.gov/current/title-16/chapter-I/subchapter-B/part-255",
}
CLEAR = re.compile(r"(?<![\w#])(?:#ad\b|#advert\w*|#sponsored\b|ad\s*[:|\-]|advertisement\b|sponsored\b|"
                   r"paid partnership\b|paid ad\b|#paidpartnership\b)", re.I)
AMBIGUOUS = re.compile(r"(?<!\w)#(?:sp|spon|collab|ambassador|thanks|partner|client|gifted|gift|advisor|"
                       r"consultant|affiliate)\b", re.I)
TEMPLATES = [
    ("demo", "Watch what the {name} does in five seconds", ""),
    ("before-after", "Before and after the {name}", "a real before and after, filmed by you"),
    ("pov", "POV: you finally got the {name}", ""),
    ("how-to", "3 ways to use the {name}", ""),
    ("gift", "A gift under {price_up} that is not another candle", ""),
    ("unboxing", "Unboxing the {name}", ""),
    ("question", "Would you put this in your room?", ""),
    ("explain", "The {name}, explained in 10 seconds", ""),
    ("price", "This is {price}. Here is everything it does.", ""),
    ("tested", "I used the {name} every day for a week. Honest take.", "you really used it every day for a week"),
]
SAFE_ZONE = ("keep text in the middle of the frame: the app's caption and buttons cover the bottom and the "
             "right edge")


class AdsError(Exception):
    pass


# ---------- helpers ----------

def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise AdsError("%s is not valid JSON: %s" % (path, e))


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def write_text(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def parse_date(s, what="date"):
    try:
        return datetime.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise AdsError("%s must be YYYY-MM-DD, got %r" % (what, s))


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:48] or "ad"


def norm(s):
    return " ".join(str(s).lower().split())


def load_copy_lint(path=COPY_PATH):
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location("ecom_copy_lint", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def teardowns(data_dir):
    out = []
    for path in sorted(glob.glob(os.path.join(data_dir, "teardown", "*.json"))):
        doc = read_json(path, {}) or {}
        out.append(doc)
    return out


def words(text):
    return re.findall(r"[a-z0-9']+", str(text).lower())


def shared_runs(text, other, n=5):
    """Runs of n+ words that appear in both texts (longest first, merged)."""
    a, b = words(text), words(other)
    if len(a) < n or len(b) < n:
        return []
    grams = set(tuple(b[i:i + n]) for i in range(len(b) - n + 1))
    hits, i = [], 0
    while i <= len(a) - n:
        if tuple(a[i:i + n]) in grams:
            j = i + n
            while j < len(a) and tuple(a[j - n + 1:j + 1]) in grams:
                j += 1
            hits.append(" ".join(a[i:j]))
            i = j
        else:
            i += 1
    return hits


# ---------- hooks ----------

def price_up(p):
    """A round 'under' figure: 49 -> $50, 24 -> $25, 120 -> $125."""
    p = float(p)
    step = 5 if p < 200 else 25
    v = (int(p) // step + 1) * step
    return "$%d" % v


def hook_bank(product, tds=()):
    name = (product.get("name") or "product").strip()
    price = product.get("price")
    hooks = []
    for i, (angle, tpl, needs) in enumerate(TEMPLATES):
        if "{price" in tpl and not price:
            continue
        text = tpl.format(name=name.lower() if name.isupper() else name,
                          price=("$%s" % ("%g" % float(price))) if price else "",
                          price_up=price_up(price) if price else "")
        hooks.append({"id": "h%d" % (i + 1), "angle": angle, "text": text, "needs": needs, "source": "template"})
    seen = []
    for td in tds:
        for h in td.get("hooks") or []:
            seen.append({"store": td.get("store", ""), "hook": h,
                         "note": "study the angle; never reuse the words"})
        for ad in td.get("ads") or []:
            if ad.get("hook"):
                seen.append({"store": td.get("store", ""), "hook": ad["hook"],
                             "note": "study the angle; never reuse the words"})
    return {"product": name, "hooks": hooks, "seen": seen}


# ---------- script ----------

def beats(seconds):
    """Beat plan scaled to the length: (name, start, end)."""
    s = float(seconds)
    if s < 6 or s > 60:
        raise AdsError("--seconds must be 6 to 60")
    marks = [("hook", 0.0, min(2.0, s * 0.15)), ("setup", None, s * 0.33), ("demo", None, s * 0.66),
             ("offer", None, s * 0.86), ("cta", None, s)]
    out, t = [], 0.0
    for name, start, end in marks:
        start = t if start is None else start
        out.append((name, round(start, 1), round(end, 1)))
        t = end
    return out


def build_script(product, brand, hook, seconds=15, creator="", paid=False, cfg=None):
    name = product.get("name") or "the product"
    copy = product.get("copy") or {}
    bullets = [b for b in (copy.get("bullets") or []) if not str(b).startswith("TODO")][:3]
    if not bullets:
        bullets = ["%s in use, close up" % name]
    b = product.get("bundle") or {}
    offer = b.get("label") or (("Buy %s, get %s free" % (b["buy"], b["get"])) if b.get("buy") and b.get("get") else "")
    domain = (brand or {}).get("domain") or ((cfg or {}).get("store") or {}).get("domain") or "your site"
    disclose = bool(paid or creator)
    shots = []
    for nm, start, end in beats(seconds):
        if nm == "hook":
            shot = {"beat": nm, "start": start, "end": end, "shot": "the %s already doing its thing in the first "
                    "frame, phone held vertical, no logo intro" % name, "on_screen": hook, "voice": hook}
            if disclose:
                shot["on_screen"] = "Ad: " + hook
                shot["voice"] = "Ad. " + hook
                shot["disclosure"] = "'Ad' on screen from 0 s and said out loud first"
        elif nm == "setup":
            shot = {"beat": nm, "start": start, "end": end, "shot": "wide: where it lives (shelf, desk, room)",
                    "on_screen": copy.get("subhead") or name, "voice": copy.get("subhead") or ""}
        elif nm == "demo":
            span = (end - start) / float(len(bullets))
            for i, bl in enumerate(bullets):
                shots.append({"beat": "demo", "start": round(start + i * span, 1), "end": round(start + (i + 1) * span, 1),
                              "shot": "close-up, hands in frame: " + bl, "on_screen": short(bl), "voice": bl})
            continue
        elif nm == "offer":
            shot = {"beat": nm, "start": start, "end": end, "shot": "the product boxed, or the set if there is a bundle",
                    "on_screen": offer or ("$%g" % float(product["price"]) if product.get("price") else name),
                    "voice": offer or ""}
        else:
            shot = {"beat": nm, "start": start, "end": end, "shot": "the product on, your logo text, the link",
                    "on_screen": "%s" % domain, "voice": "Get it at %s." % domain}
        shots.append(shot)
    caption = "%s %s" % (hook, domain)
    if disclose:
        caption = "#ad " + caption
    return {"status": "draft", "format": "9:16, 1080 x 1920", "seconds": seconds, "hook": hook,
            "creator": creator, "paid": disclose, "shots": shots, "caption": caption,
            "notes": [SAFE_ZONE, "film it yourself or with a creator: never reuse another store's video or sound "
                      "you do not have the rights to", "show only what your own sample really does"]}


def short(text, n=6):
    w = str(text).split()
    return " ".join(w[:n]) + ("..." if len(w) > n else "")


def script_md(doc, slug):
    lines = ["# Ad script %s (%s, %ss)" % (slug, doc["format"], doc["seconds"]), "",
             "Status: **%s**. Hook: \"%s\"" % (doc["status"], doc["hook"]), "",
             "| time | beat | shot | on screen | voice |", "| --- | --- | --- | --- | --- |"]
    for s in doc["shots"]:
        lines.append("| %.1f-%.1f s | %s | %s | %s | %s |" % (s["start"], s["end"], s["beat"], s["shot"],
                                                               s["on_screen"], s["voice"]))
    lines += ["", "Caption: " + doc["caption"], ""] + ["- " + n for n in doc["notes"]]
    return "\n".join(lines) + "\n"


# ---------- lint ----------

def _f(sev, cat, msg, quote="", src="", fix=""):
    return {"severity": sev, "category": cat, "message": msg, "quote": quote, "source": SRC.get(src, src), "fix": fix}


def disclosure_check(caption, on_screen="", voice="", video=False):
    """Paid/gifted content: is the disclosure clear, early, and (in video) both seen and heard?"""
    out = []
    cap = caption or ""
    m = CLEAR.search(cap)
    amb = AMBIGUOUS.findall(cap)
    if not m:
        if amb:
            out.append(_f("ERROR", "disclosure", "only an unclear tag (%s)" % ", ".join(sorted(set(amb))),
                          ", ".join(sorted(set(amb))), "disclose", "start the caption with \"#ad\" or \"Ad:\""))
        else:
            out.append(_f("ERROR", "disclosure", "no ad disclosure in the caption", "", "disclose",
                          "start the caption with \"#ad\" or \"Ad:\""))
    else:
        before = cap[:m.start()]
        if len(before) > 100 or len(re.findall(r"#\w+", before)) >= 2:
            out.append(_f("WARN", "disclosure", "the disclosure comes late (after %d characters / other hashtags)"
                          % len(before), m.group(0), "faq", "move it to the very start"))
    if video:
        if not CLEAR.search(on_screen or ""):
            out.append(_f("ERROR", "disclosure", "no 'Ad' on screen in the video itself", "", "faq",
                          "put 'Ad' on screen from the first second"))
        if not re.search(r"(?<!\w)(?:ad|sponsored|paid partnership|advertisement)(?!\w)", voice or "", re.I):
            out.append(_f("ERROR", "disclosure", "the disclosure is not said out loud", "", "faq",
                          "say 'Ad' (or 'this is sponsored') at the start"))
    return out


def copying_check(text, tds, n=5):
    out = []
    for td in tds:
        name = str(td.get("store") or "").strip()
        if len(name) >= 3 and re.search(r"(?<![\w.])" + re.escape(name) + r"(?!\w)", text, re.I):
            out.append(_f("ERROR", "copying", "names the store you studied", name, "",
                          "your ads never name that store"))
        pool = list(td.get("hooks") or []) + list(td.get("text_sample") or []) + \
            [a.get("hook", "") for a in (td.get("ads") or [])]
        for p in pool:
            for run in shared_runs(text, p, n):
                out.append(_f("ERROR", "copying", "copies %d words from %s" % (len(run.split()), name or "a teardown"),
                              run, "", "write your own line"))
    return out


def lint_ad(text, product=None, tds=(), paid=False, on_screen="", voice="", video=False, today=None, cl=None):
    product = product or {}
    out = []
    if paid:
        out.extend(disclosure_check(text, on_screen, voice, video))
    out.extend(copying_check(" ".join([text, on_screen, voice]), tds))
    cl = cl if cl is not None else load_copy_lint()
    if cl:
        others = []
        for f in cl.lint_text(" \n".join([text, on_screen, voice]), product, "ad", today, ()):
            others.append(_f(f["severity"], f["category"], f["message"], f["quote"], f["source"], f["fix"]))
        out.extend(others)
    else:
        out.append(_f("WARN", "claims", "ecom-copy is not installed next to this folder: claims were not checked",
                      "", "", "install the whole ecom-skill pack"))
    return {"findings": out, "errors": sum(1 for f in out if f["severity"] == "ERROR"),
            "warnings": sum(1 for f in out if f["severity"] == "WARN")}


def lint_script(doc, product, tds, today=None, cl=None):
    on = " | ".join(s.get("on_screen", "") for s in doc.get("shots", []))
    first = (doc.get("shots") or [{}])[0]
    voice = " ".join(s.get("voice", "") for s in doc.get("shots", []))
    res = lint_ad(doc.get("caption", ""), product, tds, bool(doc.get("paid")), first.get("on_screen", ""),
                  first.get("voice", ""), True, today, cl)
    if not doc.get("paid"):
        extra = lint_ad(on + " " + voice, product, tds, False, today=today, cl=cl)
        seen = set((f["message"], f["quote"]) for f in res["findings"])
        for f in extra["findings"]:
            if (f["message"], f["quote"]) not in seen:
                res["findings"].append(f)
        res["errors"] = sum(1 for f in res["findings"] if f["severity"] == "ERROR")
        res["warnings"] = sum(1 for f in res["findings"] if f["severity"] == "WARN")
    return res


def lint_report(res, label):
    lines = []
    for f in res["findings"]:
        lines.append("%-5s %-10s %s%s" % (f["severity"], f["category"], f["message"],
                                          (": \"%s\"" % f["quote"]) if f["quote"] else ""))
        if f["fix"]:
            lines.append("      fix: " + f["fix"])
        if f["source"]:
            lines.append("      rule: " + f["source"])
    verdict = "FAIL" if res["errors"] else ("PASS with warnings" if res["warnings"] else "PASS")
    lines.append("%s: %s. %d error%s, %d warning%s." % (label, verdict, res["errors"],
                                                       "" if res["errors"] == 1 else "s", res["warnings"],
                                                       "" if res["warnings"] == 1 else "s"))
    return "\n".join(lines)


# ---------- approve ----------

def yes_line(slug):
    return "yes, run ad %s" % slug


def check_yes(said, slug):
    return norm(said).rstrip(".!") == norm(yes_line(slug))


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Ad Maker: hooks, 9:16 scripts, disclosure lint.")
    ap.add_argument("--dir", default="store")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("hooks")
    p.add_argument("--write", action="store_true")
    p = sub.add_parser("script")
    p.add_argument("--hook", required=True, help="a hook id from hooks.json (h3) or your own line in quotes")
    p.add_argument("--seconds", type=float, default=15)
    p.add_argument("--creator", default="")
    p.add_argument("--paid", action="store_true")
    p.add_argument("--slug")
    p = sub.add_parser("lint")
    p.add_argument("--text")
    p.add_argument("--file")
    p.add_argument("--script")
    p.add_argument("--paid", action="store_true", help="paid, gifted or affiliate: needs a disclosure")
    p = sub.add_parser("approve")
    p.add_argument("slug")
    p.add_argument("--yes", required=True, help="the user's words, exactly as typed")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        today = parse_date(a.today, "--today") if a.today else datetime.date.today()
        d = a.dir
        product = read_json(os.path.join(d, "product.json"), {}) or {}
        brand = read_json(os.path.join(d, "brand.json"), {}) or {}
        cfg = read_json(os.path.join(d, "config.json"), {}) or {}
        tds = teardowns(d)
        ads_dir = os.path.join(d, "ads")
        if a.cmd == "hooks":
            bank = hook_bank(product, tds)
            bank["updated"] = today.isoformat()
            if a.write:
                write_json(os.path.join(ads_dir, "hooks.json"), bank)
            if a.json:
                print(json.dumps(bank, indent=2, ensure_ascii=False))
            else:
                print("HOOKS for %s" % bank["product"])
                for h in bank["hooks"]:
                    print("  %-4s %-13s %s%s" % (h["id"], h["angle"], h["text"],
                                                ("   (only if %s)" % h["needs"]) if h["needs"] else ""))
                if bank["seen"]:
                    print("SEEN IN YOUR MARKET (study the angle, never reuse the words)")
                    for s in bank["seen"]:
                        print("  %s: \"%s\"" % (s["store"], s["hook"]))
                if a.write:
                    print("Wrote %s." % os.path.join(ads_dir, "hooks.json"))
            return 0
        if a.cmd == "script":
            hook = a.hook
            hook_id = hook if re.match(r"^h\d+$", hook) else ""
            if hook_id:
                bank = read_json(os.path.join(ads_dir, "hooks.json")) or hook_bank(product, tds)
                found = [h for h in bank["hooks"] if h["id"] == hook]
                if not found:
                    raise AdsError("no hook %s: run ads.py hooks" % hook)
                hook = found[0]["text"]
            doc = build_script(product, brand, hook, a.seconds, a.creator, a.paid, cfg)
            slug = a.slug or slugify("%s-%s" % (product.get("name") or "ad", hook_id or slugify(hook)[:24]))
            doc["slug"] = slug
            doc["created"] = today.isoformat()
            res = lint_script(doc, product, tds, today)
            doc["lint"] = {"errors": res["errors"], "warnings": res["warnings"]}
            write_json(os.path.join(ads_dir, slug + ".json"), doc)
            write_text(os.path.join(ads_dir, slug + ".md"), script_md(doc, slug))
            if a.json:
                print(json.dumps(doc, indent=2, ensure_ascii=False))
            else:
                print(script_md(doc, slug).rstrip())
                print()
                print(lint_report(res, "lint"))
                print("Wrote %s (.json and .md). Status draft: nothing is posted. When it is filmed and lint "
                      "passes, the yes line is: \"%s\"" % (os.path.join(ads_dir, slug), yes_line(slug)))
            return 2 if res["errors"] else 0
        if a.cmd == "lint":
            if a.script:
                doc = read_json(os.path.join(ads_dir, a.script + ".json"))
                if not doc:
                    raise AdsError("no script %s in %s" % (a.script, ads_dir))
                res = lint_script(doc, product, tds, today)
                label = a.script
            else:
                text = a.text
                if a.file:
                    with open(a.file, encoding="utf-8") as fh:
                        text = fh.read()
                if text is None:
                    raise AdsError("give --text, --file or --script")
                res = lint_ad(text, product, tds, a.paid, today=today)
                label = a.file or "text"
            print(json.dumps(res, indent=2, ensure_ascii=False) if a.json else lint_report(res, label))
            return 2 if res["errors"] else 0
        if a.cmd == "approve":
            path = os.path.join(ads_dir, a.slug + ".json")
            doc = read_json(path)
            if not doc:
                raise AdsError("no script %s in %s" % (a.slug, ads_dir))
            res = lint_script(doc, product, tds, today)
            if res["errors"]:
                raise AdsError("lint has %d error%s: fix them first (ads.py lint --script %s)"
                               % (res["errors"], "" if res["errors"] == 1 else "s", a.slug))
            if not check_yes(a.yes, a.slug):
                raise AdsError("not a yes for this ad. The yes line is exactly: \"%s\"" % yes_line(a.slug))
            doc["status"] = "approved"
            doc["approval"] = {"said": a.yes, "date": today.isoformat(), "action": yes_line(a.slug)}
            write_json(path, doc)
            print("Approved %s: \"%s\" recorded on %s. Launch it yourself in your ad account; nothing was posted."
                  % (a.slug, a.yes, today.isoformat()))
            return 0
    except AdsError as e:
        print("ads.py: %s" % e, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
