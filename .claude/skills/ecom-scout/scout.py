#!/usr/bin/env python3
"""Store Scout for ecom-skill: finds the stores and products that are taking off. Standard library only.

    python3 scout.py add --store "Lumora" --url https://lumora.co --product "Sunset Lamp" \\
        --views 41200000 --views-source https://www.tiktok.com/@... --ad-count 148 \\
        --first-seen 2026-10-11 --price 49 [--est-revenue 612000 --revenue-source URL] [--note "..."]
    python3 scout.py score                 # score every candidate, write it back, ranked table
    python3 scout.py show                  # the ranked list as it is, no scoring, no network
    python3 scout.py inspect https://store.example   # read a store's PUBLIC catalogue
    python3 scout.py inspect URL --pages 2 --refresh  # at most 2 pages of 250 products, skip the cache

Every command takes --dir (the data folder, default store), --today YYYY-MM-DD and --json.
Lumora and the other names in these usage lines are example data from the reel's story.

Where the evidence comes from (Claude collects it, the user can check every link):
  views        the public view count of the post or ad that made the product take off
               (TikTok, Instagram, YouTube). views_source is that post's URL. Required.
  ad_count     active ads for the store in the public Meta Ad Library
               (https://www.facebook.com/ads/library/) or TikTok's Creative Center / ad library.
  first_seen   the day the product first showed up: the earliest ad or post, or the product's
               created_at from `inspect`.
  price        the store's selling price for the product.
  est_monthly_revenue  optional. Only a figure someone published or a third-party estimate with
               its source (--revenue-source). Never guessed. Unknown stays null and scores 0.

THE SCORE (0 to 100: the sum of these points, kept between 0 and 100)
  views              >= 10M: 30   >= 1M: 22   >= 250K: 15   >= 50K: 8   > 0: 3
  first_seen age     <= 30 days: 20   <= 60: 15   <= 90: 10   <= 180: 5   older or unknown: 0
  ad_count           >= 100: 20   >= 50: 15   >= 20: 10   >= 5: 5   else 0
                     (many live ads usually means the ads pay for themselves; it is not proof)
  price band         inside config niche.price_band (default [20, 80]): 15
                     within 25% outside the band: 7   else or unknown: 0
  est revenue/month  >= 250K: 15   >= 100K: 12   >= 25K: 8   > 0: 4   unknown: 0
  avoid list         product or store matches a word in config niche.avoid: -25 (and flagged)

A score ranks attention. It does not predict sales, and nothing here is financial advice.

inspect: reads only what a store publishes to everyone.
  1. robots.txt (RFC 9309 longest-match rules, with * and $). A disallowed path is not fetched.
  2. Shopify's public catalogue: /products.json?limit=250&page=N (at most --pages pages, default 4).
     Product count, variant prices (min, median, max), share of products with a compare-at price,
     sold-out products, the earliest and the newest created_at, products added in the last 90 days.
  3. If there is no products.json (not Shopify, or turned off): /sitemap.xml, and the product
     sitemaps it lists (at most 3), for a count of product URLs.
  Anything else: status unknown. Claude can read the store in the user's own browser instead.

Politeness, all enforced: one request at a time with a 1 s pause, User-Agent
ecom-skill/1.0, 20 s timeout, no retries. HTTP 401, 403 or 429 stops inspect at once: status
blocked, nothing more is fetched from that store in this run, and the tool never switches
user agents or IPs to get around it. Answers are cached in store/cache/scout/ for 24 hours.

Files: store/viral.json {"updated", "candidates": [Candidate]} (Candidate:
{"store", "url", "product", "evidence": {"views", "views_source", "ad_count",
"est_monthly_revenue", "first_seen", "price"}, "score", "why", ...}), store/config.json (niche).
"""

import argparse
import datetime
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "ecom-skill/1.0 (+https://github.com/Jakeschincariol/ecom-skill)"
TIMEOUT = 20
PAUSE = 1.0
CACHE_TTL = 24 * 3600
BLOCK_CODES = (401, 403, 429)
DEFAULT_NICHE = {"keywords": [], "price_band": [20, 80], "avoid": []}


class ScoutError(Exception):
    pass


class HttpError(Exception):
    """A non-2xx answer from http_get."""

    def __init__(self, code, body=b""):
        Exception.__init__(self, "HTTP %d" % code)
        self.code = code
        self.body = body or b""


def http_get(url, headers=None):
    """The only network call in this tool (tests replace it). Returns the body as bytes."""
    h = {"User-Agent": UA, "Accept": "application/json, text/xml, text/plain, */*"}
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


# ---------------------------------------------------------------- files and config

def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise ScoutError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def load_niche(data_dir):
    """config.json "niche" with defaults for any key left out."""
    cfg = read_json(os.path.join(data_dir, "config.json"), {}) or {}
    niche = dict(DEFAULT_NICHE)
    niche.update(cfg.get("niche") or {})
    band = niche.get("price_band") or DEFAULT_NICHE["price_band"]
    try:
        lo, hi = float(band[0]), float(band[1])
    except (TypeError, ValueError, IndexError):
        raise ScoutError("config niche.price_band must be [low, high], got %r" % (band,))
    niche["price_band"] = [min(lo, hi), max(lo, hi)]
    niche["avoid"] = [str(a) for a in (niche.get("avoid") or [])]
    return niche


def today_from(value):
    if not value:
        return datetime.date.today()
    return parse_date(value, "--today")


def parse_date(value, what="date"):
    try:
        return datetime.datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise ScoutError("%s must be YYYY-MM-DD, got %r" % (what, value))


def is_url(s):
    p = urllib.parse.urlparse(str(s or ""))
    return p.scheme in ("http", "https") and bool(p.netloc)


def host_of(url):
    p = urllib.parse.urlparse(url if "://" in url else "https://" + url)
    return (p.netloc or "").lower()


def base_url(url):
    p = urllib.parse.urlparse(url if "://" in url else "https://" + url)
    if not p.netloc:
        raise ScoutError("not a store URL: %r" % url)
    return "%s://%s" % (p.scheme or "https", p.netloc.lower())


def money(x):
    return "$" + "{:,.2f}".format(float(x))


def short_num(n):
    n = float(n)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= div:
            return ("%.1f" % (n / div)).rstrip("0").rstrip(".") + suf
    return "%d" % n


# ---------------------------------------------------------------- candidates

def make_candidate(store, url, product, views, views_source, ad_count=0, first_seen=None, price=None,
                   est_revenue=None, revenue_source="", note=""):
    if not str(store or "").strip():
        raise ScoutError("--store is required")
    if not is_url(url):
        raise ScoutError("--url must be the store's http(s) address, got %r" % url)
    if not is_url(views_source):
        raise ScoutError("--views-source must be the URL of the post or ad with those views")
    try:
        views = int(views)
        ad_count = int(ad_count or 0)
    except (TypeError, ValueError):
        raise ScoutError("--views and --ad-count are whole numbers")
    if views < 0 or ad_count < 0:
        raise ScoutError("--views and --ad-count cannot be negative")
    if first_seen:
        first_seen = parse_date(first_seen, "--first-seen").isoformat()
    if est_revenue is not None:
        if not is_url(revenue_source):
            raise ScoutError("an --est-revenue needs --revenue-source (the URL it came from); "
                             "leave it out when nobody published one")
        est_revenue = float(est_revenue)
    if price is not None:
        price = round(float(price), 2)
    return {
        "store": str(store).strip(),
        "url": base_url(url),
        "product": str(product or "").strip(),
        "evidence": {
            "views": views,
            "views_source": views_source,
            "ad_count": ad_count,
            "est_monthly_revenue": est_revenue,
            "revenue_source": revenue_source or "",
            "first_seen": first_seen,
            "price": price,
        },
        "score": None,
        "why": [],
        "note": note or "",
    }


def add_candidate(data, cand, today, replace=False):
    for i, c in enumerate(data["candidates"]):
        if host_of(c.get("url", "")) == host_of(cand["url"]) and \
                c.get("product", "").lower() == cand["product"].lower():
            if not replace:
                raise ScoutError("%s / %s is already on the list (use --replace to overwrite)"
                                 % (cand["store"], cand["product"]))
            keep = c.get("catalog")
            data["candidates"][i] = cand
            if keep:
                cand["catalog"] = keep
            break
    else:
        data["candidates"].append(cand)
    data["updated"] = today.isoformat()
    return cand


def load_viral(data_dir):
    data = read_json(os.path.join(data_dir, "viral.json"), None) or {}
    data.setdefault("updated", "")
    data.setdefault("candidates", [])
    return data


# ---------------------------------------------------------------- the score

def views_points(v):
    v = v or 0
    for limit, pts in ((10000000, 30), (1000000, 22), (250000, 15), (50000, 8)):
        if v >= limit:
            return pts
    return 3 if v > 0 else 0


def age_points(days):
    if days is None or days < 0:
        return 0
    for limit, pts in ((30, 20), (60, 15), (90, 10), (180, 5)):
        if days <= limit:
            return pts
    return 0


def ads_points(n):
    n = n or 0
    for limit, pts in ((100, 20), (50, 15), (20, 10), (5, 5)):
        if n >= limit:
            return pts
    return 0


def price_points(price, band):
    if price is None:
        return 0
    lo, hi = band
    if lo <= price <= hi:
        return 15
    if lo * 0.75 <= price <= hi * 1.25:
        return 7
    return 0


def revenue_points(r):
    if r is None:
        return 0
    for limit, pts in ((250000, 15), (100000, 12), (25000, 8)):
        if r >= limit:
            return pts
    return 4 if r > 0 else 0


def avoid_hits(cand, avoid):
    text = " ".join([cand.get("store", ""), cand.get("product", ""), cand.get("note", "")]).lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    hits = []
    for a in avoid:
        toks = re.findall(r"[a-z0-9]+", a.lower())
        # every word of the avoid phrase, allowing a plural s ("toys" hits "kids toy")
        if toks and all(t in words or t.rstrip("s") in words or t + "s" in words for t in toks):
            hits.append(a)
    return hits


def score_candidate(cand, today, niche):
    """Score one candidate. Returns (score, why). Pure."""
    ev = cand.get("evidence") or {}
    why = []
    total = 0
    pts = views_points(ev.get("views"))
    total += pts
    why.append("+%d views %s" % (pts, short_num(ev.get("views") or 0)))
    days = None
    if ev.get("first_seen"):
        days = (today - parse_date(ev["first_seen"])).days
    pts = age_points(days)
    total += pts
    why.append("+%d first seen %s" % (pts, "%d days ago" % days if days is not None else "unknown"))
    pts = ads_points(ev.get("ad_count"))
    total += pts
    why.append("+%d %d active ads" % (pts, ev.get("ad_count") or 0))
    price = ev.get("price")
    pts = price_points(price, niche["price_band"])
    total += pts
    band = "%s-%s" % (money(niche["price_band"][0]), money(niche["price_band"][1]))
    why.append("+%d price %s (band %s)" % (pts, money(price) if price is not None else "unknown", band))
    rev = ev.get("est_monthly_revenue")
    pts = revenue_points(rev)
    total += pts
    why.append("+%d est revenue %s" % (pts, "$%s/mo" % short_num(rev) if rev is not None else "unknown"))
    hits = avoid_hits(cand, niche.get("avoid") or [])
    if hits:
        total -= 25
        why.append("-25 on your avoid list: %s" % ", ".join(hits))
    return max(0, min(100, total)), why


def missing(cand):
    ev = cand.get("evidence") or {}
    out = []
    for k in ("first_seen", "price", "est_monthly_revenue"):
        if ev.get(k) is None:
            out.append(k)
    if not ev.get("ad_count"):
        out.append("ad_count")
    return out


def score_all(data, today, niche):
    for c in data["candidates"]:
        c["score"], c["why"] = score_candidate(c, today, niche)
    data["candidates"].sort(key=lambda c: (-(c.get("score") or 0), c.get("store", "").lower()))
    data["updated"] = today.isoformat()
    return data["candidates"]


def render_scores(cands, today, niche):
    lines = ["Stores scored %s (price band %s to %s)" % (today.isoformat(), money(niche["price_band"][0]),
                                                         money(niche["price_band"][1])), ""]
    lines.append("  %2s  %5s  %-12s  %-24s  %7s  %4s  %-10s  %8s" % (
        "#", "score", "store", "product", "views", "ads", "first seen", "price"))
    for i, c in enumerate(cands, 1):
        ev = c.get("evidence") or {}
        lines.append("  %2d  %5s  %-12s  %-24s  %7s  %4d  %-10s  %8s" % (
            i, "" if c.get("score") is None else c["score"], c.get("store", "")[:12],
            c.get("product", "")[:24], short_num(ev.get("views") or 0), ev.get("ad_count") or 0,
            ev.get("first_seen") or "?", money(ev["price"]) if ev.get("price") is not None else "?"))
    lines.append("")
    for i, c in enumerate(cands, 1):
        lines.append("  %d. %s, %s  %s" % (i, c.get("store"), c.get("product"), c.get("url")))
        for w in c.get("why") or []:
            lines.append("       " + w)
        miss = missing(c)
        if miss:
            lines.append("       to fill: " + ", ".join(miss))
        lines.append("       views source: " + ((c.get("evidence") or {}).get("views_source") or "MISSING"))
        cat = c.get("catalog")
        if cat and cat.get("status") == "ok":
            lines.append("       catalogue: %s products, earliest %s, %s added in the last 90 days" % (
                cat.get("products"), cat.get("earliest_created") or "?", cat.get("added_last_90_days")))
    if not cands:
        lines.append("  no candidates yet: add them with `scout.py add` (see SKILL.md).")
    lines.append("")
    lines.append("A score ranks attention. It does not predict sales. Not financial advice.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- robots.txt (RFC 9309)

def parse_robots(text, agent="ecom-skill"):
    """Rules for our agent: the group naming it, else the * group. Returns [(allow, pattern)]."""
    groups = []
    cur_agents, cur_rules, last_was_agent = [], [], False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip().lower(), val.strip()
        if key == "user-agent":
            if not last_was_agent and (cur_agents or cur_rules):
                groups.append((cur_agents, cur_rules))
                cur_agents, cur_rules = [], []
            cur_agents.append(val.lower())
            last_was_agent = True
        elif key in ("allow", "disallow"):
            last_was_agent = False
            if val:
                cur_rules.append((key == "allow", val))
        else:
            last_was_agent = False
    if cur_agents or cur_rules:
        groups.append((cur_agents, cur_rules))
    mine = [r for a, r in groups if any(x != "*" and x in agent.lower() for x in a)]
    if mine:
        return [rule for rules in mine for rule in rules]
    return [rule for a, rules in groups if "*" in a for rule in rules]


def _rule_regex(pattern):
    end = pattern.endswith("$")
    body = pattern[:-1] if end else pattern
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.compile(rx + ("$" if end else ""))


def robots_allows(rules, path):
    """Longest matching rule wins; on a tie, allow wins. No rule: allowed."""
    best = None
    for allow, pattern in rules:
        if _rule_regex(pattern).match(path):
            key = (len(pattern), allow)
            if best is None or key > best:
                best = key
    return True if best is None else best[1]


# ---------------------------------------------------------------- the catalogue

def summarize_products(products, today):
    """Pure: numbers from a Shopify products.json product list."""
    prices, created, newest = [], [], []
    on_sale = sold_out = recent = variants = 0
    for p in products:
        vs = p.get("variants") or []
        variants += len(vs)
        pp = []
        sale = False
        for v in vs:
            try:
                price = float(v.get("price"))
            except (TypeError, ValueError):
                continue
            pp.append(price)
            try:
                ca = float(v.get("compare_at_price") or 0)
            except (TypeError, ValueError):
                ca = 0
            if ca > price + 0.005:
                sale = True
        prices.extend(pp)
        if sale:
            on_sale += 1
        if vs and not any(v.get("available") for v in vs):
            sold_out += 1
        c = (p.get("created_at") or "")[:10]
        if c:
            created.append(c)
            try:
                if (today - parse_date(c)).days <= 90:
                    recent += 1
            except ScoutError:
                pass
            newest.append({"title": p.get("title", ""), "created": c, "type": p.get("product_type", ""),
                           "price": min(pp) if pp else None})
    newest.sort(key=lambda x: x["created"], reverse=True)
    n = len(products)
    return {
        "products": n,
        "variants": variants,
        "price_min": min(prices) if prices else None,
        "price_median": round(statistics.median(prices), 2) if prices else None,
        "price_max": max(prices) if prices else None,
        "on_sale_pct": round(100.0 * on_sale / n, 1) if n else 0.0,
        "sold_out": sold_out,
        "earliest_created": min(created) if created else None,
        "newest_created": max(created) if created else None,
        "added_last_90_days": recent,
        "newest": newest[:5],
    }


def sitemap_locs(xml_text):
    return [m.strip() for m in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml_text)]


class Fetcher(object):
    """One store, one run: cache, pause, robots and the stop-on-block rule."""

    def __init__(self, cache_dir, refresh=False, pause=PAUSE):
        self.cache_dir = cache_dir
        self.refresh = refresh
        self.pause = pause
        self.calls = 0
        self.blocked = None

    def _cache_path(self, url):
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", url.split("://", 1)[-1])[:150]
        return os.path.join(self.cache_dir, safe)

    def get(self, url):
        if self.blocked:
            raise HttpError(self.blocked)
        path = self._cache_path(url)
        if not self.refresh and os.path.exists(path) and time.time() - os.path.getmtime(path) < CACHE_TTL:
            with open(path, "rb") as fh:
                return fh.read()
        if self.calls and self.pause:
            time.sleep(self.pause)
        self.calls += 1
        try:
            body = http_get(url)
        except HttpError as e:
            if e.code in BLOCK_CODES:
                self.blocked = e.code
            raise
        os.makedirs(self.cache_dir, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(body)
        return body


def inspect_store(url, today, cache_dir, pages=4, refresh=False, pause=PAUSE):
    """Read a store's public catalogue. Never raises for network trouble: it reports a status."""
    base = base_url(url)
    out = {"url": base, "checked": today.isoformat(), "platform": "unknown", "status": "unknown",
           "source": "", "note": "", "requests": 0}
    f = Fetcher(os.path.join(cache_dir, "scout", host_of(base)), refresh=refresh, pause=pause)

    def finish(status, note=""):
        out["status"] = status
        if note:
            out["note"] = note
        out["requests"] = f.calls
        return out

    rules = []
    try:
        rules = parse_robots(f.get(base + "/robots.txt").decode("utf-8", "replace"))
    except HttpError as e:
        if e.code in BLOCK_CODES:
            return finish("blocked", "robots.txt answered HTTP %d: the store does not want automated "
                                     "reading. Stopped. Read it in your own browser if you want." % e.code)
        if e.code >= 500:
            return finish("unknown", "robots.txt answered HTTP %d (server error): per RFC 9309 that means "
                                     "do not crawl. Try again later." % e.code)
    except Exception as e:  # DNS, timeout, refused
        return finish("unknown", "the store did not answer (%s)" % e.__class__.__name__)

    products, blocked_note = [], ""
    if robots_allows(rules, "/products.json"):
        for page in range(1, max(1, int(pages)) + 1):
            try:
                body = f.get("%s/products.json?limit=250&page=%d" % (base, page))
            except HttpError as e:
                if e.code in BLOCK_CODES:
                    return finish("blocked", "products.json answered HTTP %d. Stopped: no retries, no other "
                                             "user agents." % e.code)
                break
            except Exception:
                break
            try:
                batch = json.loads(body.decode("utf-8", "replace")).get("products")
            except (ValueError, AttributeError):
                batch = None
            if not isinstance(batch, list):
                break
            out["platform"] = "shopify"
            products.extend(batch)
            if len(batch) < 250:
                break
        else:
            out["note"] = "stopped at %d pages; there may be more products" % pages
    else:
        blocked_note = "robots.txt disallows /products.json, so it was not read. "

    if out["platform"] == "shopify":
        out.update(summarize_products(products, today))
        out["source"] = base + "/products.json"
        return finish("ok", out["note"])

    if not robots_allows(rules, "/sitemap.xml"):
        return finish("unknown", blocked_note + "robots.txt disallows /sitemap.xml too.")
    try:
        index = f.get(base + "/sitemap.xml").decode("utf-8", "replace")
    except HttpError as e:
        if e.code in BLOCK_CODES:
            return finish("blocked", blocked_note + "sitemap.xml answered HTTP %d. Stopped." % e.code)
        return finish("unknown", blocked_note + "no public catalogue (sitemap.xml: HTTP %d)." % e.code)
    except Exception as e:
        return finish("unknown", blocked_note + "sitemap.xml did not load (%s)." % e.__class__.__name__)
    locs = sitemap_locs(index)
    if "<sitemapindex" in index:
        maps = [u for u in locs if "product" in u.lower()][:3]
        urls = []
        for m in maps:
            path = urllib.parse.urlparse(m).path or "/"
            if not robots_allows(rules, path):
                continue
            try:
                urls.extend(sitemap_locs(f.get(m.replace("&amp;", "&")).decode("utf-8", "replace")))
            except HttpError as e:
                if e.code in BLOCK_CODES:
                    return finish("blocked", blocked_note + "a product sitemap answered HTTP %d. Stopped." % e.code)
                continue
            except Exception:
                continue
    else:
        urls = locs
    product_urls = [u for u in urls if "/products/" in u or "/product/" in u]
    out["sitemap_products"] = len(product_urls)
    out["source"] = base + "/sitemap.xml"
    if product_urls:
        return finish("ok", blocked_note + "count from the sitemap only: no prices or dates.")
    return finish("unknown", blocked_note + "no product URLs in the sitemap.")


def attach_catalog(data, result):
    """Put an ok inspect result on the candidates for that store. Returns how many."""
    n = 0
    for c in data["candidates"]:
        if host_of(c.get("url", "")) == host_of(result["url"]):
            cat = dict((k, result.get(k)) for k in (
                "checked", "status", "source", "products", "price_min", "price_median", "price_max",
                "on_sale_pct", "earliest_created", "newest_created", "added_last_90_days",
                "sitemap_products") if k in result)
            want = (c.get("product") or "").lower()
            for p in result.get("newest") or []:
                if want and want in p["title"].lower():
                    cat["product_created"] = p["created"]
                    break
            c["catalog"] = cat
            n += 1
    return n


def render_inspect(r):
    lines = ["%s  (%s, checked %s)" % (r["url"], r.get("platform"), r.get("checked")),
             "  status: %s" % r["status"]]
    if r.get("products") is not None:
        lines += [
            "  products: %d (%d variants)" % (r["products"], r.get("variants", 0)),
            "  prices: %s to %s, median %s" % (
                money(r["price_min"]) if r.get("price_min") is not None else "?",
                money(r["price_max"]) if r.get("price_max") is not None else "?",
                money(r["price_median"]) if r.get("price_median") is not None else "?"),
            "  with a compare-at price: %s%%   sold out: %d" % (r.get("on_sale_pct"), r.get("sold_out", 0)),
            "  earliest product: %s   newest: %s   added in the last 90 days: %d" % (
                r.get("earliest_created"), r.get("newest_created"), r.get("added_last_90_days", 0)),
            "  newest products:"]
        for p in r.get("newest") or []:
            lines.append("    %s  %-40s %s" % (p["created"], p["title"][:40],
                                               money(p["price"]) if p.get("price") is not None else ""))
    if r.get("sitemap_products") is not None:
        lines.append("  product URLs in the sitemap: %d" % r["sitemap_products"])
    if r.get("note"):
        lines.append("  note: " + r["note"])
    if r.get("source"):
        lines.append("  source: " + r["source"])
    lines.append("  requests: %d" % r.get("requests", 0))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default="store", help="data folder (default store)")
    common.add_argument("--today", help="pretend today is YYYY-MM-DD")
    common.add_argument("--json", action="store_true", help="machine output")
    ap = argparse.ArgumentParser(description="Store Scout: viral stores and products, scored.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("add", parents=[common], help="add a candidate with its evidence")
    p.add_argument("--store", required=True)
    p.add_argument("--url", required=True, help="the store's address")
    p.add_argument("--product", required=True)
    p.add_argument("--views", required=True, type=int)
    p.add_argument("--views-source", required=True, help="URL of the post or ad with those views")
    p.add_argument("--ad-count", type=int, default=0, help="active ads in the public ad libraries")
    p.add_argument("--first-seen", help="YYYY-MM-DD")
    p.add_argument("--price", type=float)
    p.add_argument("--est-revenue", type=float, help="published monthly revenue estimate (needs a source)")
    p.add_argument("--revenue-source", default="")
    p.add_argument("--note", default="")
    p.add_argument("--replace", action="store_true", help="overwrite the same store + product")

    sub.add_parser("score", parents=[common], help="score every candidate, write it back, ranked table")
    sub.add_parser("show", parents=[common], help="print viral.json as it is")

    p = sub.add_parser("inspect", parents=[common], help="read a store's public catalogue")
    p.add_argument("url")
    p.add_argument("--pages", type=int, default=4, help="at most this many pages of 250 (default 4)")
    p.add_argument("--refresh", action="store_true", help="ignore the 24 h cache")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return run(args)
    except ScoutError as exc:
        sys.stderr.write("scout: %s\n" % exc)
        return 1


def run(args):
    today = today_from(args.today)
    path = os.path.join(args.dir, "viral.json")

    if args.cmd == "inspect":
        r = inspect_store(args.url, today, os.path.join(args.dir, "cache"), pages=args.pages,
                          refresh=args.refresh)
        data = load_viral(args.dir)
        if r["status"] == "ok" and attach_catalog(data, r):
            write_json(path, data)
            r["attached_to_candidates"] = True
        if args.json:
            print(json.dumps(r, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_inspect(r))
        return 0 if r["status"] == "ok" else 1

    data = load_viral(args.dir)
    if args.cmd == "add":
        cand = make_candidate(args.store, args.url, args.product, args.views, args.views_source,
                              ad_count=args.ad_count, first_seen=args.first_seen, price=args.price,
                              est_revenue=args.est_revenue, revenue_source=args.revenue_source,
                              note=args.note)
        add_candidate(data, cand, today, replace=args.replace)
        write_json(path, data)
        if args.json:
            print(json.dumps(cand, indent=2, ensure_ascii=False))
        else:
            print("added %s / %s to %s" % (cand["store"], cand["product"], path))
            miss = missing(cand)
            if miss:
                print("still to fill: %s (see SKILL.md)" % ", ".join(miss))
        return 0

    niche = load_niche(args.dir)
    if args.cmd == "score":
        score_all(data, today, niche)
        write_json(path, data)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_scores(data["candidates"], today, niche))
    return 0


if __name__ == "__main__":
    sys.exit(main())
