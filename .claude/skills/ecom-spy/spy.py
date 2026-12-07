#!/usr/bin/env python3
"""Ad Spy for ecom-skill: reverse engineers a store's marketing from public sources. Standard library only.

    python3 spy.py fetch https://store.example [--store "Name"]   # read the public homepage
    python3 spy.py parse saved.html --url https://store.example   # a page saved from your own browser
    python3 spy.py add-ad SLUG --link URL --hook "POV: your room at 6pm" --format "ugc 9s" \\
        --first-seen 2026-11-20 [--last-seen 2026-12-05] [--platform tiktok] [--creator @name] [--note ...]
    python3 spy.py report SLUG            # hooks, channel share, offer, posting cadence
    python3 spy.py list                   # the teardowns in store/teardown/

Every command takes --dir (the data folder, default store), --today YYYY-MM-DD and --json.

What fetch reads from the homepage (one public GET, the same page any visitor gets):
  announcement   text inside elements whose class or id says announcement / promo-bar / top-bar
  offers         from the visible text: "buy 2 get 1 free", "N% off", "free shipping over $X",
                 free shipping, "spend $X", bundle and save, subscribe and save, free gift
  price_points   the standalone prices shown on the page ($45.00, "Sale price $30.00")
  pixels         tracking pixels found by their script signatures (Meta Pixel fbevents.js / fbq(,
                 TikTok analytics.tiktok.com / ttq.load, Google tag gtag/js, Google Tag Manager
                 gtm.js, Pinterest pintrk, Snap snaptr, Microsoft UET bat.bing.com, Microsoft
                 Clarity, Reddit, X, Criteo, AdRoll, Hotjar, PostHog) and, on Shopify, the names in
                 the store's web pixel list. A pixel says where a store CAN measure ads. It does not
                 prove spend.
  apps           app scripts (Klaviyo, Attentive, Postscript, Omnisend, Judge.me, Loox, Yotpo,
                 Okendo, Stamped, Rebuy, Recharge, Ordergroove, Smile.io, Gorgias, Intelligems,
                 Privy, Afterpay, Klarna, Shop Pay ...)
  text_sample    the page's own phrases (5+ words). ecom-build's sweep checks your site against
                 them so you never ship their copy. It is for comparison only: never reuse it.

Ads come from the public ad libraries, read by Claude or the user in a browser:
  Meta Ad Library      https://www.facebook.com/ads/library/  (search the store's page name)
  TikTok Creative Center Top Ads  https://ads.tiktok.com/business/creativecenter/  (a curated
                       set of top ads, not every ad; https://ads.tiktok.com/help/article/top-ads)
  TikTok ad library    https://library.tiktok.com/ads
add-ad records one ad: its link, the hook (the first line said or shown), the format and the
day it was first seen. report turns the ads into:
  hooks      every hook, repeats first, then the longest running
  channels   share of the recorded ads per platform, in percent
  cadence    ads first seen in the last 28 days, per week and per day
  longest    the ad that ran longest (an ad that keeps running usually pays; it is not proof)

Politeness, all enforced: robots.txt is read first (RFC 9309 longest match) and a disallowed
page is not fetched. One request at a time, User-Agent ecom-skill/1.0, 20 s timeout, no
retries. HTTP 401, 403 or 429, or a CAPTCHA / challenge page: stop and say so. Never another
user agent, never a proxy, never a login. Pages are cached in store/cache/spy/ for 24 hours.

Files: store/teardown/<slug>.json {"store", "url", "fetched", "platform", "offers", "announcement",
"pixels", "apps", "price_points", "ads", "hooks", "channels", "summary", "text_sample"}.
"""

import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = "ecom-skill/1.0 (+https://github.com/Jakeschincariol/ecom-skill)"
TIMEOUT = 20
PAUSE = 1.0           # seconds between robots.txt and the page
CACHE_TTL = 24 * 3600
BLOCK_CODES = (401, 403, 429)
TEXT_SAMPLE_MAX = 150

# name, script signatures (lower case, searched in the raw page), Shopify web pixel name words
PIXELS = [
    ("Meta Pixel", ["connect.facebook.net", "fbevents.js", "fbq(", "facebook_pixel",
                    "metaapp_system_user_token"], ["facebook", "meta pixel"]),
    ("TikTok Pixel", ["analytics.tiktok.com", "ttq.load", "tiktok_pixel", "tiktok-pixel"], ["tiktok"]),
    ("Google tag", ["googletagmanager.com/gtag/js", "google_tag_ids", "gtag("],
     ["ga4", "google ads", "googleads", "google analytics"]),
    ("Google Tag Manager", ["googletagmanager.com/gtm.js", "gtm.start"], ["tag manager"]),
    ("Pinterest Tag", ["s.pinimg.com/ct/", "pintrk("], ["pinterest"]),
    ("Snap Pixel", ["sc-static.net/scevent", "snaptr("], ["snapchat", "snap pixel"]),
    ("Microsoft Advertising UET", ["bat.bing.com"], ["bing", "microsoft ads", "microsoft advertising"]),
    ("Microsoft Clarity", ["clarity.ms/tag"], ["clarity"]),
    ("Reddit Pixel", ["redditstatic.com/ads", "rdt("], ["reddit"]),
    ("X Pixel", ["static.ads-twitter.com", "twq("], ["twitter"]),
    ("Criteo", ["static.criteo.net", "dynamic.criteo.com"], ["criteo"]),
    ("AdRoll", ["s.adroll.com"], ["adroll"]),
    ("Hotjar", ["static.hotjar.com"], ["hotjar"]),
    ("PostHog", ["posthog.init", "i.posthog.com", "posthog.com/static"], ["posthog"]),
]
# where a pixel's owner sells ads (for the channel hint)
PIXEL_CHANNEL = {"Meta Pixel": "meta", "TikTok Pixel": "tiktok", "Google tag": "google",
                 "Pinterest Tag": "pinterest", "Snap Pixel": "snapchat", "Reddit Pixel": "reddit",
                 "X Pixel": "x", "Microsoft Advertising UET": "microsoft"}
APPS = [
    ("Klaviyo (email, SMS)", ["static.klaviyo.com"]),
    ("Attentive (SMS)", ["cdn.attn.tv", "attentivemobile"]),
    ("Postscript (SMS)", ["sdk.postscript.io"]),
    ("Omnisend (email)", ["omnisnippet", "omnisrc.com"]),
    ("Judge.me (reviews)", ["judge.me"]),
    ("Loox (reviews)", ["loox.io"]),
    ("Yotpo (reviews)", ["yotpo.com"]),
    ("Okendo (reviews)", ["okendo.io"]),
    ("Stamped (reviews)", ["stamped.io"]),
    ("Rebuy (upsells)", ["rebuyengine.com"]),
    ("ReConvert (post-purchase)", ["reconvert"]),
    ("Recharge (subscriptions)", ["rechargecdn.com", "rechargepayments.com"]),
    ("Ordergroove (subscriptions)", ["ordergroove.com"]),
    ("Smile.io (loyalty)", ["js.smile.io", "smile-shopify"]),
    ("Gorgias (support chat)", ["gorgias.chat", "gorgias.io"]),
    ("Intelligems (price tests)", ["intelligems"]),
    ("Privy (pop-ups)", ["privy.com"]),
    ("Afterpay (pay later)", ["afterpay"]),
    ("Klarna (pay later)", ["klarna"]),
    ("Shop Pay", ["shopify_pay", "shop-pay"]),
]
PLATFORMS = [
    ("shopify", ["cdn.shopify.com", "shopify.theme", "myshopify.com"]),
    ("woocommerce", ["woocommerce"]),
    ("bigcommerce", ["bigcommerce.com"]),
    ("wix", ["static.parastorage.com", "wix.com"]),
    ("squarespace", ["squarespace.com", "static1.squarespace"]),
    ("webflow", ["webflow.com", "data-wf-site"]),
]
BLOCK_MARKERS = ("cf-chl-", "cf_chl_opt", 'id="px-captcha"', "g-recaptcha", "verify you are human",
                 "verify you are a human", "_incapsula_resource", "press & hold", "press &amp; hold")
BLOCK_TITLES = ("just a moment", "attention required", "access denied", "robot or human",
                "are you a robot", "too many requests", "request blocked", "security check")
ANN_WORDS = ("announcement", "promo-bar", "promobar", "top-bar", "topbar", "notice-bar", "ticker")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
        "track", "wbr"}
SKIP = {"script", "style", "noscript", "svg", "template", "head", "title"}
NUM = {"one": 1, "two": 2, "three": 3, "four": 4}
PLATFORM_HOSTS = [("facebook.com", "meta"), ("instagram.com", "meta"), ("fb.com", "meta"),
                  ("tiktok.com", "tiktok"), ("youtube.com", "youtube"), ("youtu.be", "youtube"),
                  ("adstransparency.google.com", "google"), ("pinterest.", "pinterest"),
                  ("snapchat.com", "snapchat")]


class SpyError(Exception):
    pass


class HttpError(Exception):
    def __init__(self, code, body=b""):
        Exception.__init__(self, "HTTP %d" % code)
        self.code = code
        self.body = body or b""


def http_get(url, headers=None):
    """The only network call in this tool (tests replace it). Returns the body as bytes."""
    h = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        raise HttpError(e.code, body)


# ---------------------------------------------------------------- small helpers

def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise SpyError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def parse_date(value, what="date"):
    try:
        return datetime.datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise SpyError("%s must be YYYY-MM-DD, got %r" % (what, value))


def today_from(value):
    return parse_date(value, "--today") if value else datetime.date.today()


def is_url(s):
    p = urllib.parse.urlparse(str(s or ""))
    return p.scheme in ("http", "https") and bool(p.netloc)


def base_url(url):
    p = urllib.parse.urlparse(url if "://" in url else "https://" + url)
    if not p.netloc:
        raise SpyError("not a store URL: %r" % url)
    return "%s://%s" % (p.scheme or "https", p.netloc.lower())


def slugify(text):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return s or "store"


def slug_for(url, store=""):
    if store:
        return slugify(store)
    host = urllib.parse.urlparse(base_url(url)).netloc
    host = re.sub(r"^www\.", "", host.split(":")[0])
    parts = host.split(".")
    return slugify(parts[0] if len(parts) > 1 else host)


def money(x):
    return "$" + "{:,.2f}".format(float(x))


def clean(s):
    return " ".join(str(s).split())


# ---------------------------------------------------------------- robots.txt (RFC 9309)

def parse_robots(text, agent="ecom-skill"):
    groups, cur_agents, cur_rules, last_agent = [], [], [], False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, val = [x.strip() for x in line.split(":", 1)]
        key = key.lower()
        if key == "user-agent":
            if not last_agent and (cur_agents or cur_rules):
                groups.append((cur_agents, cur_rules))
                cur_agents, cur_rules = [], []
            cur_agents.append(val.lower())
            last_agent = True
        else:
            last_agent = False
            if key in ("allow", "disallow") and val:
                cur_rules.append((key == "allow", val))
    if cur_agents or cur_rules:
        groups.append((cur_agents, cur_rules))
    mine = [r for a, r in groups if any(x != "*" and x in agent for x in a)]
    if mine:
        return [x for r in mine for x in r]
    return [x for a, r in groups if "*" in a for x in r]


def robots_allows(rules, path):
    best = None
    for allow, pattern in rules:
        end = pattern.endswith("$")
        body = pattern[:-1] if end else pattern
        rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body) + ("$" if end else "")
        if re.match(rx, path):
            key = (len(pattern), allow)
            if best is None or key > best:
                best = key
    return True if best is None else best[1]


# ---------------------------------------------------------------- page parsing

class _Page(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.stack = []        # (tag, is_announcement)
        self.skip = 0
        self.chunks = []
        self.ann = []
        self.title = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "title":
            self._in_title = True
        if tag in VOID:
            return
        a = dict((k.lower(), v or "") for k, v in attrs)
        label = (a.get("class", "") + " " + a.get("id", "")).lower()
        self.stack.append((tag, any(w in label for w in ANN_WORDS)))
        if tag in SKIP:
            self.skip += 1

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                for t, _ in self.stack[i:]:
                    if t in SKIP:
                        self.skip -= 1
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._in_title:
            self.title.append(data)
        if self.skip > 0:
            return
        text = clean(data)
        if not text:
            return
        self.chunks.append(text)
        if any(is_ann for _, is_ann in self.stack):
            self.ann.append(text)


def visible_text(page):
    """(chunks, announcement chunks, title) of an HTML page."""
    p = _Page()
    try:
        p.feed(page)
        p.close()
    except Exception:
        pass
    return p.chunks, p.ann, clean(" ".join(p.title))


def shopify_pixel_names(raw):
    """Names and configs in Shopify's webPixelsConfigList, if the page has one."""
    i = raw.find("webPixelsConfigList")
    if i < 0:
        return []
    j = raw.find("[", i)
    if j < 0:
        return []
    depth, k, in_str, esc = 0, j, False, False
    while k < len(raw):
        c = raw[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                break
        k += 1
    try:
        arr = json.loads(raw[j:k + 1])
    except ValueError:
        return []
    out = []
    for e in arr if isinstance(arr, list) else []:
        if isinstance(e, dict):
            out.append(" ".join(str(e.get(x) or "") for x in ("name", "configuration")).lower())
    return out


def detect(raw_lower, table):
    return [name for name, sigs in table if any(s in raw_lower for s in sigs)]


def detect_pixels(raw_lower, pixel_names):
    found = []
    for name, sigs, words in PIXELS:
        if any(s in raw_lower for s in sigs) or any(w in n for n in pixel_names for w in words):
            found.append(name)
    return found


def detect_platform(raw_lower):
    for name, sigs in PLATFORMS:
        if any(s in raw_lower for s in sigs):
            return name
    return "unknown"


def _n(s):
    s = s.lower()
    return NUM.get(s, int(s) if s.isdigit() else 0)


OFFER_RULES = [
    ("buy_x_get_y", re.compile(r"\bbuy\s+(\d+|one|two|three|four)\s*,?\s*(?:get|\+)\s*(\d+|one|two|three)"
                               r"\s+(free|\d{1,2}\s*%\s*off|half off)", re.I)),
    ("free_shipping_over", re.compile(r"free\s+(?:standard\s+|us\s+|u\.s\.\s+|express\s+)?shipping[^.$]{0,30}?"
                                      r"(?:over|above|on orders over|of|\+)\s*\$\s?(\d+(?:\.\d\d)?)", re.I)),
    ("percent_off", re.compile(r"(\d{1,2})\s*%\s*off", re.I)),
    ("spend_threshold", re.compile(r"\bspend\s+\$\s?(\d+(?:\.\d\d)?)", re.I)),
    ("free_shipping", re.compile(r"\bfree\s+(?:standard\s+|us\s+|u\.s\.\s+|express\s+|worldwide\s+)?shipping",
                                 re.I)),
    ("bundle", re.compile(r"\bbundle\s*(?:&|and|\+)\s*save|build your own bundle", re.I)),
    ("subscribe", re.compile(r"\bsubscribe\s*(?:&|and|\+)\s*save", re.I)),
    ("free_gift", re.compile(r"\bfree\s+(?:gift|welcome kit|mystery gift)|gift with purchase", re.I)),
]


def find_offers(chunks):
    """Pure: offers in visible text, each {"type", "value", "text"}, de-duplicated."""
    out, seen = [], set()
    for text in chunks:
        if len(text) > 400:
            continue
        found_over = False
        for kind, rx in OFFER_RULES:
            for m in rx.finditer(text):
                if kind == "free_shipping" and found_over:
                    continue
                if kind == "buy_x_get_y":
                    value = "buy %d get %d %s" % (_n(m.group(1)), _n(m.group(2)), clean(m.group(3)).lower())
                elif kind in ("free_shipping_over", "spend_threshold"):
                    value = float(m.group(1))
                    found_over = found_over or kind == "free_shipping_over"
                elif kind == "percent_off":
                    value = int(m.group(1))
                else:
                    value = True
                key = (kind, str(value), text.lower())
                if key in seen:
                    continue
                seen.add(key)
                out.append({"type": kind, "value": value, "text": text[:200]})
    return out


PRICE_ONLY = re.compile(r"^(?:from\s+|sale price\s*|regular price\s*|now\s+)?\$\s?(\d[\d,]*(?:\.\d{2})?)"
                        r"(?:\s*(?:usd|cad|aud))?$", re.I)


def find_prices(chunks):
    """Pure: standalone prices on the page -> (sorted unique list, {price: count})."""
    counts = {}
    for text in chunks:
        m = PRICE_ONLY.match(text.strip())
        if m:
            v = float(m.group(1).replace(",", ""))
            if v > 0:
                counts[v] = counts.get(v, 0) + 1
    return sorted(counts), counts


def text_sample(chunks, title=""):
    out, seen = [], set()
    for t in ([title] if title else []) + chunks:
        t = t.strip()
        if len(t.split()) < 5 or t.startswith(("{", "[", "<")):
            continue
        k = t.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(t[:300])
        if len(out) >= TEXT_SAMPLE_MAX:
            break
    return out


def is_block_page(raw_lower, title):
    t = title.lower()
    if any(w in t for w in BLOCK_TITLES):
        return True
    return len(raw_lower) < 20000 and any(m in raw_lower for m in BLOCK_MARKERS)


def parse_page(body, url):
    """Pure: everything fetch reads from one homepage. body is bytes or str."""
    raw = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    low = raw.lower().replace("\\/", "/")
    chunks, ann, title = visible_text(raw)
    if is_block_page(low, title):
        return {"blocked": True, "title": title}
    prices, counts = find_prices(chunks)
    ann_text = []
    for a in ann:
        if a not in ann_text and not PRICE_ONLY.match(a) and len(a) > 3:
            ann_text.append(a)
    return {
        "blocked": False,
        "title": title,
        "platform": detect_platform(low),
        "announcement": " | ".join(ann_text[:6]),
        "offers": find_offers(chunks),
        "price_points": prices,
        "price_counts": dict((str(k), v) for k, v in counts.items()),
        "pixels": detect_pixels(low, shopify_pixel_names(raw)),
        "apps": detect(low, APPS),
        "text_sample": text_sample(chunks, title),
    }


# ---------------------------------------------------------------- teardowns

def empty_teardown(store, url):
    return {"store": store, "url": url, "fetched": "", "platform": "unknown", "offers": [], "announcement": "",
            "pixels": [], "apps": [], "price_points": [], "ads": [], "hooks": [], "channels": {},
            "summary": [], "text_sample": []}


def teardown_path(data_dir, slug):
    return os.path.join(data_dir, "teardown", slug + ".json")


def load_teardown(data_dir, slug, must=True):
    path = teardown_path(data_dir, slug)
    td = read_json(path, None)
    if td is None:
        if must:
            raise SpyError("no teardown called %s in %s/teardown/ (run `spy.py fetch URL` first, or `list`)"
                           % (slug, data_dir))
        return None
    base = empty_teardown(td.get("store", slug), td.get("url", ""))
    base.update(td)
    return base


def merge_page(td, page, fetched):
    for k in ("platform", "announcement", "offers", "price_points", "pixels", "apps", "text_sample"):
        td[k] = page[k]
    td["fetched"] = fetched
    td["summary"] = build_summary(td, None)
    return td


def offer_line(o):
    t = o["type"]
    if t == "buy_x_get_y":
        return o["value"]
    if t == "percent_off":
        return "%d%% off" % o["value"]
    if t == "free_shipping_over":
        return "free shipping over %s" % money(o["value"])
    if t == "spend_threshold":
        return "spend %s" % money(o["value"])
    return t.replace("_", " ")


def offers_text(offers):
    seen = []
    for o in offers:
        s = offer_line(o)
        if s not in seen:
            seen.append(s)
    return ", ".join(seen)


# ---------------------------------------------------------------- ads and the report

def platform_of(link):
    host = urllib.parse.urlparse(link).netloc.lower()
    for frag, plat in PLATFORM_HOSTS:
        if frag in host:
            return plat
    return ""


def make_ad(link, hook, fmt, first_seen, last_seen=None, platform="", creator="", note=""):
    if not is_url(link):
        raise SpyError("--link must be the ad's public URL (Meta Ad Library, TikTok Creative Center ...)")
    plat = (platform or platform_of(link)).lower()
    if not plat:
        raise SpyError("cannot tell the platform from %s: pass --platform" % link)
    if not clean(hook):
        raise SpyError("--hook is the ad's first line, said or shown")
    fs = parse_date(first_seen, "--first-seen")
    ls = parse_date(last_seen, "--last-seen") if last_seen else None
    if ls and ls < fs:
        raise SpyError("--last-seen is before --first-seen")
    return {"platform": plat, "link": link, "hook": clean(hook), "format": clean(fmt or ""),
            "first_seen": fs.isoformat(), "last_seen": ls.isoformat() if ls else None,
            "creator": creator or "", "note": note or ""}


def add_ad(td, ad):
    for a in td["ads"]:
        if a.get("link") == ad["link"]:
            raise SpyError("that ad is already recorded (same link)")
    ad["id"] = "ad%d" % (len(td["ads"]) + 1)
    td["ads"].append(ad)
    return ad


def analyse_ads(ads, today):
    """Pure: hooks, channel share, cadence, formats and the longest-running ad."""
    by_hook = {}
    for a in ads:
        k = a["hook"].lower()
        h = by_hook.setdefault(k, {"hook": a["hook"], "count": 0, "first_seen": a["first_seen"], "days": 0})
        h["count"] += 1
        h["first_seen"] = min(h["first_seen"], a["first_seen"])
        end = parse_date(a.get("last_seen") or today.isoformat())
        h["days"] = max(h["days"], (end - parse_date(a["first_seen"])).days)
    hooks = sorted(by_hook.values(), key=lambda h: (-h["count"], -h["days"], h["hook"].lower()))
    plat = {}
    for a in ads:
        plat[a["platform"]] = plat.get(a["platform"], 0) + 1
    n = len(ads)
    channels = dict((p, round(100.0 * c / n, 1)) for p, c in sorted(plat.items(), key=lambda x: (-x[1], x[0])))
    fmts = {}
    for a in ads:
        f = a.get("format") or "unknown"
        fmts[f] = fmts.get(f, 0) + 1
    recent = [a for a in ads if 0 <= (today - parse_date(a["first_seen"])).days < 28]
    cadence = None
    if len(ads) >= 2:
        cadence = {"window_days": 28, "new_ads": len(recent), "per_week": round(len(recent) / 4.0, 1),
                   "per_day": round(len(recent) / 28.0, 2)}
    longest = None
    for a in ads:
        end = parse_date(a.get("last_seen") or today.isoformat())
        d = (end - parse_date(a["first_seen"])).days
        if longest is None or d > longest[0]:
            longest = (d, a)
    return {"ads": n, "hooks": hooks, "channels": channels, "formats": fmts, "cadence": cadence,
            "longest": {"days": longest[0], "hook": longest[1]["hook"], "link": longest[1]["link"]}
            if longest else None}


def build_summary(td, today, analysis=None):
    s = []
    s.append("Platform: %s" % td.get("platform", "unknown"))
    if td.get("announcement"):
        s.append("Announcement bar: %s" % td["announcement"])
    if td.get("offers"):
        s.append("Offers on the homepage: %s" % offers_text(td["offers"]))
    pp = td.get("price_points") or []
    if pp:
        s.append("Price points: %s to %s (%d distinct)" % (money(pp[0]), money(pp[-1]), len(pp)))
    if td.get("pixels"):
        chans = sorted(set(PIXEL_CHANNEL[p] for p in td["pixels"] if p in PIXEL_CHANNEL))
        s.append("Pixels: %s%s" % (", ".join(td["pixels"]),
                                   " (can measure ads on %s)" % ", ".join(chans) if chans else ""))
    if td.get("apps"):
        s.append("Apps: %s" % ", ".join(td["apps"]))
    if analysis and analysis["ads"]:
        s.append("Ads recorded: %d; channel share %s" % (
            analysis["ads"], ", ".join("%s %s%%" % (k, ("%g" % v)) for k, v in analysis["channels"].items())))
        if analysis["hooks"]:
            s.append("Top hook: \"%s\"" % analysis["hooks"][0]["hook"])
        if analysis["cadence"]:
            c = analysis["cadence"]
            s.append("Cadence: %d new ads in the last 28 days (%g a week)" % (c["new_ads"], c["per_week"]))
        if analysis["longest"]:
            s.append("Longest running: \"%s\", %d days" % (analysis["longest"]["hook"], analysis["longest"]["days"]))
    return s


def report(td, today):
    a = analyse_ads(td["ads"], today)
    td["hooks"] = [h["hook"] for h in a["hooks"]]
    td["channels"] = a["channels"]
    td["summary"] = build_summary(td, today, a)
    return a


def render_report(td, a, today):
    lines = ["%s  %s  (report %s, homepage read %s)" % (td["store"], td["url"], today.isoformat(),
                                                       td.get("fetched") or "never"), ""]
    for s in td["summary"]:
        lines.append("  " + s)
    if a["hooks"]:
        lines += ["", "  hooks (repeats first, then longest running):"]
        for h in a["hooks"]:
            lines.append("    %dx  %3d days  %s" % (h["count"], h["days"], h["hook"]))
    if a["formats"]:
        lines += ["", "  formats: " + ", ".join("%s %d" % (k, v) for k, v in
                                                sorted(a["formats"].items(), key=lambda x: -x[1]))]
    if not a["ads"]:
        lines += ["", "  no ads recorded yet: look the store up in the Meta Ad Library and TikTok's ad",
                  "  library, then `spy.py add-ad` (see SKILL.md)."]
    lines += ["", "  This is what they do in public. Learn the pattern; write your own words."]
    return "\n".join(lines) + "\n"


def render_fetch(td, path):
    lines = ["%s  %s  read %s -> %s" % (td["store"], td["url"], td["fetched"], path)]
    for s in td["summary"]:
        lines.append("  " + s)
    lines.append("  text_sample: %d phrases kept for ecom-build's sweep (never reuse them)" % len(td["text_sample"]))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- fetch

def fetch_home(url, cache_dir, refresh=False):
    """robots.txt, then the homepage. Returns (body bytes, note). Raises SpyError when it must stop."""
    base = base_url(url)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", base.split("://", 1)[1])
    path = os.path.join(cache_dir, "spy", safe + "-home.html")
    if not refresh and os.path.exists(path) and time.time() - os.path.getmtime(path) < CACHE_TTL:
        with open(path, "rb") as fh:
            return fh.read(), "from the cache (under 24 h old)"
    try:
        rules = parse_robots(http_get(base + "/robots.txt").decode("utf-8", "replace"))
    except HttpError as e:
        if e.code in BLOCK_CODES:
            raise SpyError("robots.txt answered HTTP %d: the store does not want automated reading. Stopped. "
                           "Read the page in your own browser and use `spy.py parse` on a saved copy." % e.code)
        if e.code >= 500:
            raise SpyError("robots.txt answered HTTP %d: per RFC 9309 that means do not crawl. Try later." % e.code)
        rules = []
    except SpyError:
        raise
    except Exception as e:
        raise SpyError("the store did not answer (%s)" % e.__class__.__name__)
    if not robots_allows(rules, "/"):
        raise SpyError("robots.txt disallows the homepage for automated readers. Not fetched.")
    if PAUSE:
        time.sleep(PAUSE)
    try:
        body = http_get(base + "/")
    except HttpError as e:
        if e.code in BLOCK_CODES:
            raise SpyError("the homepage answered HTTP %d. Stopped: no retries, no other user agents. Read it "
                           "in your own browser and use `spy.py parse` on a saved copy." % e.code)
        raise SpyError("the homepage answered HTTP %d" % e.code)
    except Exception as e:
        raise SpyError("the homepage did not load (%s)" % e.__class__.__name__)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(body)
    return body, ""


def run_fetch(data_dir, url, body, store, today):
    page = parse_page(body, url)
    if page["blocked"]:
        raise SpyError("the store answered with a CAPTCHA or challenge page (%s). Stopped. Read it in your own "
                       "browser and use `spy.py parse` on a saved copy." % (page["title"] or "no title"))
    base = base_url(url)
    slug = slug_for(base, store)
    td = load_teardown(data_dir, slug, must=False) or empty_teardown(store or slug, base)
    if store:
        td["store"] = store
    td["url"] = base
    merge_page(td, page, today.isoformat())
    if td["ads"]:
        report(td, today)
    path = teardown_path(data_dir, slug)
    write_json(path, td)
    return td, path


# ---------------------------------------------------------------- main

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default="store", help="data folder (default store)")
    common.add_argument("--today", help="pretend today is YYYY-MM-DD")
    common.add_argument("--json", action="store_true", help="machine output")
    ap = argparse.ArgumentParser(description="Ad Spy: a store's public marketing, taken apart.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("fetch", parents=[common], help="read a store's public homepage")
    p.add_argument("url")
    p.add_argument("--store", default="", help="the store's name (default: from the address)")
    p.add_argument("--refresh", action="store_true", help="ignore the 24 h cache")
    p = sub.add_parser("parse", parents=[common], help="read a homepage saved from your own browser")
    p.add_argument("file")
    p.add_argument("--url", required=True, help="the address the page came from")
    p.add_argument("--store", default="")
    p = sub.add_parser("add-ad", parents=[common], help="record one ad from a public ad library")
    p.add_argument("slug")
    p.add_argument("--link", required=True)
    p.add_argument("--hook", required=True)
    p.add_argument("--format", default="")
    p.add_argument("--first-seen", required=True)
    p.add_argument("--last-seen")
    p.add_argument("--platform", default="", help="meta, tiktok, youtube ... (default: from the link)")
    p.add_argument("--creator", default="")
    p.add_argument("--note", default="")
    p = sub.add_parser("report", parents=[common], help="hooks, channel share, offer, cadence")
    p.add_argument("slug")
    sub.add_parser("list", parents=[common], help="the teardowns on file")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return run(args)
    except SpyError as exc:
        sys.stderr.write("spy: %s\n" % exc)
        return 1


def run(args):
    today = today_from(args.today)
    if args.cmd in ("fetch", "parse"):
        if args.cmd == "fetch":
            body, _ = fetch_home(args.url, os.path.join(args.dir, "cache"), refresh=args.refresh)
        else:
            if not os.path.exists(args.file):
                raise SpyError("no such file: %s" % args.file)
            with open(args.file, "rb") as fh:
                body = fh.read()
        td, path = run_fetch(args.dir, args.url, body, args.store, today)
        if args.json:
            print(json.dumps(td, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_fetch(td, path))
        return 0

    if args.cmd == "list":
        folder = os.path.join(args.dir, "teardown")
        names = sorted(f[:-5] for f in os.listdir(folder) if f.endswith(".json")) if os.path.isdir(folder) else []
        rows = []
        for n in names:
            td = load_teardown(args.dir, n)
            rows.append({"slug": n, "store": td["store"], "url": td["url"], "fetched": td["fetched"],
                         "ads": len(td["ads"])})
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
        else:
            for r in rows:
                print("%-20s %-20s %-32s read %-10s %d ads" % (r["slug"], r["store"], r["url"], r["fetched"] or "never",
                                                             r["ads"]))
            if not rows:
                print("no teardowns yet: `spy.py fetch URL`")
        return 0

    td = load_teardown(args.dir, args.slug)
    if args.cmd == "add-ad":
        ad = make_ad(args.link, args.hook, args.format, args.first_seen, args.last_seen, args.platform,
                     args.creator, args.note)
        add_ad(td, ad)
        report(td, today)
        write_json(teardown_path(args.dir, args.slug), td)
        if args.json:
            print(json.dumps(ad, indent=2, ensure_ascii=False))
        else:
            print("recorded %s for %s: %s, \"%s\"" % (ad["id"], td["store"], ad["platform"], ad["hook"]))
        return 0

    a = report(td, today)
    write_json(teardown_path(args.dir, args.slug), td)
    if args.json:
        print(json.dumps({"teardown": td, "analysis": a}, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_report(td, a, today))
    return 0


if __name__ == "__main__":
    sys.exit(main())
