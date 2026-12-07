#!/usr/bin/env python3
"""Site Builder for ecom-build. Standard library only, no network.

Builds YOUR storefront as plain static HTML and CSS from your own files:
store/brand.json, store/product.json and store/config.json. It never fetches,
copies or reuses another store's text, photos, logo or reviews: `sweep`
checks the built site against what /ecom-spy recorded about the stores you
studied and fails on any long shared phrase, their name or their domain.

    python3 build.py init [--name N] [--domain D] [--tagline T] [--palette sunset|ink|sage|ocean]
                          [--accent "#B4441B"] [--heading serif|sans] [--email E] [--force]
    python3 build.py render                       # -> store/site/
    python3 build.py sweep [--min-words 6]        # clean-room check vs store/teardown/*.json
    python3 build.py check                        # everything that must be true before it goes live
    python3 build.py approve --yes "yes, publish goldhour.co"   # records your yes word for word
    add --dir DIR (data folder, default store), --json, --today YYYY-MM-DD

render writes store/site/: index.html (home), product.html (the product page),
thanks.html (where Stripe sends buyers after paying), shipping.html,
returns.html, privacy.html, terms.html, contact.html, style.css, images/.
The product page, top to bottom: announcement bar, header, gallery, title,
star rating ONLY when product.json holds real reviews, price, compare-at ONLY
when /ecom-price passed it (16 CFR 233.1), bundle options, the Stripe Payment
Link button, the delivery promise from config.ship, details, FAQ, reviews
(real ones only), footer with the policy pages.

  checkout  product.json "payment_link" (one unit) and bundle.payment_link:
            Stripe Payment Links you create in your Stripe Dashboard and
            paste in. https://buy.stripe.com/... (test links have test_).
            Payment Links cost nothing extra on standard pricing
            (https://stripe.com/pricing, checked 2026-12-06). The page
            passes utm_* from its own URL and, with PostHog on, the
            visitor's PostHog id as client_reference_id
            (https://docs.stripe.com/payment-links/url-parameters).
  analytics config growth.posthog_key (your project API key, phc_...) adds
            PostHog's own JS snippet (https://posthog.com/docs/libraries/js,
            checked 2026-12-06) to every page, api_host from
            growth.posthog_host (us.posthog.com -> us.i.posthog.com), and
            three events: product_viewed, checkout_clicked, order_completed.
  images    your own files only, listed in product.json "images" as paths
            inside store/ (e.g. "images/lamp-1.jpg"). Remote URLs are refused.
  colors    brand.json colors; button text is white or ink, whichever has the
            higher contrast (WCAG 2 ratio, 4.5:1 is the AA line).

sweep (exit 2 on FAIL)
  For every store/teardown/*.json: its store name and domain must not appear
  in the site's text, links or image paths, and no run of --min-words
  (default 6) words may be shared with its text_sample, announcement,
  offers or hooks. Also fails if your brand name is theirs.
check
  sweep + payment links (live, not test) + your own images + copy lint
  (../ecom-copy/copy_lint.py) + a contact email + the policy pages, then
  prints the exact yes line. Nothing goes live from here: you upload
  store/site/ to your host yourself, after `approve` records your yes.

Defaults used when config.json leaves a key out: store.returns_days 30,
store.email "" (check fails until set), growth.posthog_key "" (no analytics).
Policy pages are plain-language templates: read them, make them yours, and
have them checked. Not legal advice.
"""

import argparse
import datetime
import glob
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
COPY_PATH = os.path.join(HERE, "..", "ecom-copy", "copy_lint.py")
PRICE_PATH = os.path.join(HERE, "..", "ecom-price", "price.py")

PALETTES = {
    "sunset": {"ink": "#1F1A17", "paper": "#FBF7F2", "surface": "#F3EBE1", "card": "#FFFFFF", "line": "#E6DCCF",
               "muted": "#6E6259", "accent": "#B4441B", "accent_2": "#C2537A"},
    "ink": {"ink": "#111111", "paper": "#F7F7F5", "surface": "#EDEDEA", "card": "#FFFFFF", "line": "#DEDED9",
            "muted": "#62625E", "accent": "#111111", "accent_2": "#8A8A85"},
    "sage": {"ink": "#1E2620", "paper": "#F5F4EF", "surface": "#E9EAE1", "card": "#FFFFFF", "line": "#D9DBCF",
             "muted": "#5D665F", "accent": "#3F5E4A", "accent_2": "#A3B18A"},
    "ocean": {"ink": "#0F1B2A", "paper": "#F5F8FA", "surface": "#E7EEF3", "card": "#FFFFFF", "line": "#D5E0E8",
              "muted": "#56657A", "accent": "#1F5FAD", "accent_2": "#6FA3C7"},
}
FONTS = {
    "serif": 'ui-serif, "New York", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif',
    "sans": 'ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, "Helvetica Neue", '
            'Arial, sans-serif',
}
LINK_RX = re.compile(r"^https://buy\.stripe\.com/(test_)?[A-Za-z0-9]+$")
TEXT_EXT = (".html", ".css", ".txt", ".json")
EVENTS = ("product_viewed", "checkout_clicked", "order_completed")
SITE_FILES = ("index.html", "product.html", "thanks.html", "shipping.html", "returns.html", "privacy.html",
              "terms.html", "contact.html", "style.css")

# PostHog's HTML snippet loader, verbatim from https://posthog.com/docs/libraries/js (checked 2026-12-06).
# posthog-js is MIT licensed. The init call is written below with your key and host.
POSTHOG_LOADER = (
    '!function(t,e){var o,n,p,r;e.__SV||(window.posthog=e,e._i=[],e.init=function(i,s,a){function g(t,e){var o=e'
    '.split(".");2==o.length&&(t=t[o[0]],e=o[1]),t[e]=function(){t.push([e].concat(Array.prototype.slice.call('
    'arguments,0)))}}(p=t.createElement("script")).type="text/javascript",p.crossOrigin="anonymous",p.async=!0,'
    'p.src=s.api_host.replace(".i.posthog.com","-assets.i.posthog.com")+"/static/array.js",(r=t.getElementsByTag'
    'Name("script")[0]).parentNode.insertBefore(p,r);var u=e;for(void 0!==a?u=e[a]=[]:a="posthog",u.people=u.peo'
    'ple||[],Object.defineProperty(u,"toString",{configurable:!0,enumerable:!0,writable:!0,value:function(t){var'
    ' e="posthog";return"posthog"!==a&&(e+="."+a),t||(e+=" (stub)"),e}}),Object.defineProperty(u.people,"toStrin'
    'g",{configurable:!0,enumerable:!0,writable:!0,value:function(){return u.toString(1)+".people (stub)"}}),o="'
    'init capture register register_once register_for_session unregister unregister_for_session getFeatureFlag g'
    'etFeatureFlagResult isFeatureEnabled reloadFeatureFlags updateEarlyAccessFeatureEnrollment getEarlyAccessFe'
    'atures on onFeatureFlags onSessionId getSurveys getActiveMatchingSurveys renderSurvey canRenderSurvey getNe'
    'xtSurveyStep identify setPersonProperties group resetGroups setPersonPropertiesForFlags resetPersonProperti'
    'esForFlags setGroupPropertiesForFlags resetGroupPropertiesForFlags reset get_distinct_id getGroups get_sess'
    'ion_id get_session_replay_url alias set_config startSessionRecording stopSessionRecording sessionRecordingS'
    'tarted captureException loadToolbar get_property getSessionProperty createPersonProfile opt_in_capturing op'
    't_out_capturing has_opted_in_capturing has_opted_out_capturing clear_opt_in_out_capturing debug".split(" "'
    '),n=0;n<o.length;n++)g(u,o[n]);e._i.push([i,s,a])},e.__SV=1)}(document,window.posthog||[]);'
)
POSTHOG_DEFAULTS = "2026-08-30"


class BuildError(Exception):
    pass


# ---------- helpers ----------

def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise BuildError("%s is not valid JSON: %s" % (path, e))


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
        raise BuildError("%s must be YYYY-MM-DD, got %r" % (what, s))


def load_module(path, name):
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def money(x, cur="USD"):
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$", "NZD": "NZ$"}.get(cur, cur + " ")
    return sym + "{:,.2f}".format(float(x))


def num(v):
    try:
        return float(str(v).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-") or "product"


def domain_of(url):
    m = re.match(r"^(?:[a-z]+://)?(?:www\.)?([^/:?#\s]+)", str(url or "").strip().lower())
    return m.group(1) if m and "." in m.group(1) else ""


# ---------- color ----------

def _lum(hexcolor):
    h = hexcolor.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if not re.match(r"^[0-9a-fA-F]{6}$", h):
        raise BuildError("not a hex color: %r" % hexcolor)
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255.0
        out.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def contrast(a, b):
    x, y = sorted([_lum(a), _lum(b)], reverse=True)
    return (x + 0.05) / (y + 0.05)


def on_color(bg, ink="#111111", light="#FFFFFF"):
    """White or ink text on bg, whichever reads better."""
    return light if contrast(bg, light) >= contrast(bg, ink) else ink


# ---------- settings ----------

def settings(cfg, brand=None):
    cfg = cfg or {}
    st, sh, gr = (cfg.get("store") or {}), (cfg.get("ship") or {}), (cfg.get("growth") or {})
    brand = brand or {}
    transit = sh.get("transit_days") or [7, 12]
    return {
        "currency": st.get("currency", "USD"),
        "returns_days": int(st.get("returns_days", 30)),
        "email": brand.get("email") or st.get("email") or "",
        "lead": int(sh.get("supplier_lead_days", 5)),
        "transit": [int(transit[0]), int(transit[-1])],
        "free_over": float(sh.get("free_shipping_over") or 0),
        "posthog_key": (gr.get("posthog_key") or "").strip(),
        "posthog_host": api_host(gr.get("posthog_host") or "https://us.posthog.com"),
    }


def api_host(host):
    """The ingestion host for the snippet: us.posthog.com -> https://us.i.posthog.com."""
    h = str(host).strip().rstrip("/")
    if not re.match(r"^https?://", h):
        h = "https://" + h
    m = re.match(r"^https?://(us|eu)(?:\.i)?\.posthog\.com$", h)
    if m:
        return "https://%s.i.posthog.com" % m.group(1)
    return h


def make_brand(cfg, name=None, domain=None, tagline=None, palette="sunset", accent=None, heading="serif",
               email=None):
    st = (cfg or {}).get("store") or {}
    name = (name or st.get("name") or "").strip()
    if not name:
        raise BuildError("no store name: pass --name or set store.name in config.json")
    if palette not in PALETTES:
        raise BuildError("palette must be one of %s" % ", ".join(sorted(PALETTES)))
    colors = dict(PALETTES[palette])
    if accent:
        _lum(accent)
        colors["accent"] = accent
    if heading not in FONTS:
        raise BuildError("--heading must be serif or sans")
    return {"name": name, "domain": (domain or st.get("domain") or "").strip().lower(),
            "colors": colors, "fonts": {"heading": heading, "body": "sans"},
            "tagline": tagline or "", "logo_text": name, "email": email or st.get("email") or ""}


# ---------- product ----------

def offers(product, s):
    """The buy options on the page: one unit, then the bundle if it has its own link."""
    price = num(product.get("price"))
    if not price:
        raise BuildError("product.json has no price: run /ecom-price")
    name = product.get("name") or "it"
    out = [{"id": "one", "label": "1 %s" % short_name(name), "qty": 1, "charge": price, "per_unit": price,
            "link": (product.get("payment_link") or "").strip(), "note": ""}]
    b = product.get("bundle") or {}
    if b.get("buy"):
        buy, get = int(b["buy"]), int(b.get("get") or 0)
        units = buy + get
        charge = num(b.get("price")) or price * buy
        out.append({"id": "bundle", "label": b.get("label") or ("Buy %d, get %d free" % (buy, get) if get
                                                               else "%d for %s" % (buy, money(charge, s["currency"]))),
                    "qty": units, "charge": charge, "per_unit": round(charge / units, 2),
                    "link": (b.get("payment_link") or "").strip(),
                    "note": "%d units, %s each" % (units, money(charge / units, s["currency"]))})
    best = min(out, key=lambda o: o["per_unit"])
    for o in out:
        o["best_value"] = len(out) > 1 and o is best and o["per_unit"] < price - 0.005
    return out


def short_name(name):
    w = str(name).split()
    return w[-1].lower() if w else "item"


def link_problem(link):
    if not link:
        return "missing"
    if not LINK_RX.match(link):
        return "not a Stripe Payment Link (https://buy.stripe.com/...)"
    if "/test_" in link:
        return "a TEST link: create the live one before you publish"
    return ""


def real_reviews(product):
    revs = []
    for r in product.get("reviews") or []:
        rating = num(r.get("rating"))
        if rating is None or not (1 <= rating <= 5) or not str(r.get("text", "")).strip():
            continue
        revs.append({"name": r.get("name") or "Verified buyer", "rating": rating, "text": r["text"],
                     "date": r.get("date", ""), "verified": bool(r.get("verified"))})
    return revs


def compare_at_ok(product, cfg, today):
    """Show a compare-at price only when ecom-price's rule passes it."""
    if not num(product.get("compare_at")):
        return False, "no compare-at"
    price_mod = load_module(PRICE_PATH, "ecom_price")
    if price_mod is None:
        return False, "ecom-price is not installed next to this folder, so the compare-at is hidden"
    r = price_mod.compare_at_check(product, price_mod.settings(cfg), today)
    return bool(r["show"]), "; ".join(r["reasons"])


def images(product, data_dir):
    out, problems = [], []
    for i, p in enumerate(product.get("images") or []):
        src = p.get("src") if isinstance(p, dict) else p
        alt = (p.get("alt") if isinstance(p, dict) else "") or ""
        if re.match(r"^[a-z]+://", str(src), re.I) or str(src).startswith("//"):
            problems.append("images[%d] is a remote URL (%s): use your own photo saved in %s/images/"
                            % (i, src, data_dir))
            continue
        full = os.path.normpath(os.path.join(data_dir, src))
        if not full.startswith(os.path.normpath(data_dir) + os.sep):
            problems.append("images[%d] is outside %s" % (i, data_dir))
            continue
        if not os.path.isfile(full):
            problems.append("images[%d] not found: %s" % (i, full))
            continue
        out.append({"src": full, "name": "%02d-%s" % (i + 1, os.path.basename(full)), "alt": alt})
    return out, problems


# ---------- html pieces ----------

ICONS = {
    "lock": '<path d="M7 11V8a5 5 0 0 1 10 0v3"/><rect x="5" y="11" width="14" height="10" rx="2"/>',
    "truck": '<path d="M3 7h11v9H3z"/><path d="M14 10h4l3 3v3h-7"/><circle cx="7" cy="17.5" r="1.8"/>'
             '<circle cx="17" cy="17.5" r="1.8"/>',
    "return": '<path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
    "check": '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    "star": '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
}


def icon(name, cls="ic"):
    return ('<svg class="%s" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
            'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">%s</svg>' % (cls, ICONS[name]))


def stars(avg):
    full = int(round(avg))
    return "".join('<span class="st%s">%s</span>' % ("" if i < full else " off", icon("star", "ic star"))
                   for i in range(5))


def posthog_head(s):
    if not s["posthog_key"]:
        return ""
    return ("<script>\n    %s\n    posthog.init(%s, {api_host: %s, defaults: %s})\n  </script>"
            % (POSTHOG_LOADER, json.dumps(s["posthog_key"]), json.dumps(s["posthog_host"]),
               json.dumps(POSTHOG_DEFAULTS)))


def ship_line(s):
    return "Ships within %d days, then %d-%d days to your door" % (s["lead"], s["transit"][0], s["transit"][1])


def head(title, desc, brand, s, depth=""):
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>%s</title>
  <meta name="description" content="%s">
  <meta property="og:title" content="%s">
  <meta property="og:description" content="%s">
  <link rel="stylesheet" href="%sstyle.css">
  %s
</head>
<body>
""" % (esc(title), esc(desc), esc(title), esc(desc), depth, posthog_head(s))


def header(brand, product, announce, buy_href):
    bar = '<div class="announce">%s</div>\n' % esc(announce) if announce else ""
    return bar + """<header class="top">
  <div class="wrap top-in">
    <a class="logo" href="index.html">%s</a>
    <nav class="nav"><a href="product.html">Shop</a><a href="index.html#how">How it works</a><a href="index.html#faq">FAQ</a></nav>
    <a class="pill" href="%s">Buy now</a>
  </div>
</header>
""" % (esc(brand.get("logo_text") or brand["name"]), esc(buy_href))


def footer(brand, s, year):
    mail = ('<a href="mailto:%s">%s</a>' % (esc(s["email"]), esc(s["email"]))) if s["email"] else ""
    return """<footer class="foot">
  <div class="wrap foot-in">
    <div class="foot-brand"><a class="logo" href="index.html">%s</a><p>%s</p></div>
    <div><h4>Shop</h4><a href="product.html">%s</a><a href="index.html#faq">FAQ</a></div>
    <div><h4>Help</h4><a href="shipping.html">Shipping</a><a href="returns.html">Returns</a><a href="contact.html">Contact</a>%s</div>
    <div><h4>Legal</h4><a href="privacy.html">Privacy</a><a href="terms.html">Terms</a></div>
  </div>
  <div class="wrap foot-base"><span>&copy; %d %s</span><span>Payments processed securely by Stripe</span></div>
</footer>
""" % (esc(brand.get("logo_text") or brand["name"]), esc(brand.get("tagline", "")), esc(brand.get("_product", "Shop")),
       mail, year, esc(brand["name"]))


def gallery(imgs, name):
    if not imgs:
        return ('<div class="gallery"><div class="g-main ph"><span>Add your own photos to store/images/ and list '
                'them in product.json "images"</span></div></div>')
    main = imgs[0]
    thumbs = "".join('<button class="thumb%s" data-src="images/%s" aria-label="Photo %d"><img src="images/%s" alt=""></button>'
                     % (" on" if i == 0 else "", esc(im["name"]), i + 1, esc(im["name"])) for i, im in enumerate(imgs))
    return ('<div class="gallery"><div class="g-main"><img id="g-main" src="images/%s" alt="%s"></div>%s</div>'
            % (esc(main["name"]), esc(main["alt"] or name), ('<div class="thumbs">%s</div>' % thumbs) if len(imgs) > 1 else ""))


def buy_block(opts, s, product_name):
    cur = s["currency"]
    first = opts[0]
    rows = []
    for i, o in enumerate(opts):
        badge = '<span class="badge">Best value</span>' if o["best_value"] else ""
        rows.append("""<label class="opt">
        <input type="radio" name="opt" value="%s" data-link="%s" data-price="%s" data-qty="%d"%s>
        <span class="opt-main"><span class="opt-label">%s %s</span><span class="opt-note">%s</span></span>
        <span class="opt-price">%s</span>
      </label>""" % (o["id"], esc(o["link"] or "#checkout-not-connected"), esc(money(o["charge"], cur)), o["qty"],
                     " checked" if i == 0 else "", esc(o["label"]), badge, esc(o["note"]), esc(money(o["charge"], cur))))
    missing = not first["link"]
    return """<div class="opts" role="radiogroup" aria-label="Choose an option">
      %s
    </div>
    <a id="buy" class="buy%s" href="%s" data-product="%s">Buy now &middot; <span id="buy-price">%s</span></a>
    %s""" % ("\n      ".join(rows), " off" if missing else "", esc(first["link"] or "#checkout-not-connected"),
             esc(product_name), esc(money(first["charge"], cur)),
             '<p class="warn">Preview: checkout is not connected yet. Paste your Stripe Payment Link into product.json.</p>'
             if missing else "")


def perks(s):
    items = [("lock", "Secure checkout", "Paid through Stripe. We never see your card."),
             ("truck", "Delivery", ship_line(s) + "."),
             ("return", "%d-day returns" % s["returns_days"], "Changed your mind? Start a return within %d days of "
              "delivery." % s["returns_days"])]
    if s["free_over"] > 0:
        items[1] = ("truck", "Free shipping over %s" % money(s["free_over"], s["currency"]), ship_line(s) + ".")
    return '<ul class="perks">%s</ul>' % "".join(
        '<li>%s<div><strong>%s</strong><span>%s</span></div></li>' % (icon(i), esc(t), esc(d)) for i, t, d in items)


def accordion(items, open_first=False):
    out = []
    for i, (title, body) in enumerate(items):
        if not body:
            continue
        out.append('<details class="acc"%s><summary>%s<span class="plus"></span></summary><div class="acc-b">%s</div>'
                   '</details>' % (" open" if open_first and i == 0 else "", esc(title), body))
    return "\n".join(out)


def para(text):
    return "".join("<p>%s</p>" % esc(p.strip()) for p in re.split(r"\n\s*\n", str(text or "")) if p.strip())


def ul(items):
    items = [x for x in (items or []) if str(x).strip()]
    return ("<ul>%s</ul>" % "".join("<li>%s</li>" % esc(x) for x in items)) if items else ""


def specs_table(specs):
    rows = [(s.get("label"), s.get("value")) for s in (specs or []) if s.get("label")]
    return ('<dl class="specs">%s</dl>' % "".join("<div><dt>%s</dt><dd>%s</dd></div>" % (esc(a), esc(b))
                                                  for a, b in rows)) if rows else ""


def faq_block(faq):
    faq = [f for f in (faq or []) if f.get("q") and f.get("a") and not str(f.get("q")).startswith("TODO")
           and not str(f.get("a")).startswith("TODO")]
    return accordion([(f["q"], para(f["a"])) for f in faq])


def features_block(copy):
    feats = [f for f in (copy.get("features") or []) if f.get("title") and not str(f.get("title")).startswith("TODO")]
    if not feats:
        return ""
    cards = "".join('<div class="feat"><span class="num">%02d</span><h3>%s</h3><p>%s</p></div>'
                    % (i + 1, esc(f["title"]), esc(f.get("text", ""))) for i, f in enumerate(feats[:3]))
    return '<section class="band" id="how"><div class="wrap"><p class="eyebrow">How it works</p><div class="feats">%s</div></div></section>' % cards


def reviews_block(revs):
    if not revs:
        return ""
    avg = sum(r["rating"] for r in revs) / len(revs)
    cards = "".join('<figure class="rev">%s<blockquote>%s</blockquote><figcaption>%s%s</figcaption></figure>'
                    % ('<div class="stars">%s</div>' % stars(r["rating"]), esc(r["text"]), esc(r["name"]),
                       " &middot; Verified buyer" if r["verified"] else "") for r in revs[:6])
    return ('<section class="wrap reviews" id="reviews"><div class="sec-head"><h2>Reviews</h2><p>%.1f out of 5 from %d '
            'review%s</p></div><div class="revs">%s</div></section>' % (avg, len(revs), "" if len(revs) == 1 else "s", cards))


SCRIPT = """<script>
(function () {
  var buy = document.getElementById('buy'), price = document.getElementById('buy-price');
  var mobile = document.getElementById('m-buy');
  function link(base) {
    if (!base || base.charAt(0) === '#') return base;
    var q = [], p = new URLSearchParams(location.search);
    ['utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term'].forEach(function (k) {
      if (p.get(k)) q.push(k + '=' + encodeURIComponent(p.get(k)));
    });
    if (window.posthog && posthog.get_distinct_id) {
      var id = String(posthog.get_distinct_id() || '').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 200);
      if (id) q.push('client_reference_id=' + id);
    }
    return base + (q.length ? (base.indexOf('?') < 0 ? '?' : '&') + q.join('&') : '');
  }
  document.querySelectorAll('input[name=opt]').forEach(function (r) {
    r.addEventListener('change', function () {
      if (!buy) return;
      buy.setAttribute('href', r.dataset.link);
      if (mobile) mobile.setAttribute('href', r.dataset.link);
      price.textContent = r.dataset.price;
    });
  });
  [buy, mobile].forEach(function (b) {
    if (!b) return;
    b.addEventListener('click', function () {
      var r = document.querySelector('input[name=opt]:checked');
      b.setAttribute('href', link(r ? r.dataset.link : b.getAttribute('href')));
      if (window.posthog && posthog.capture) posthog.capture('checkout_clicked', {
        product: b.dataset.product || '', option: r ? r.value : 'one', quantity: r ? Number(r.dataset.qty) : 1
      });
    });
  });
  document.querySelectorAll('.thumb').forEach(function (t) {
    t.addEventListener('click', function () {
      document.getElementById('g-main').src = t.dataset.src;
      document.querySelectorAll('.thumb').forEach(function (x) { x.classList.remove('on'); });
      t.classList.add('on');
    });
  });
})();
</script>"""


def capture(event, props):
    return ("<script>window.posthog && posthog.capture && posthog.capture(%s, %s);</script>"
            % (json.dumps(event), json.dumps(props)))


# ---------- pages ----------

def css(brand):
    c = dict(PALETTES["sunset"])
    c.update(brand.get("colors") or {})
    fonts = brand.get("fonts") or {}
    hf = FONTS.get(fonts.get("heading", "serif"), fonts.get("heading") or FONTS["serif"])
    bf = FONTS.get(fonts.get("body", "sans"), fonts.get("body") or FONTS["sans"])
    on = on_color(c["accent"], c["ink"])
    return """:root{--ink:%(ink)s;--paper:%(paper)s;--surface:%(surface)s;--card:%(card)s;--line:%(line)s;--muted:%(muted)s;
--accent:%(accent)s;--accent-2:%(accent_2)s;--on-accent:%(on)s;--hf:%(hf)s;--bf:%(bf)s}
*{box-sizing:border-box;margin:0;padding:0}
html{-webkit-text-size-adjust:100%%;scroll-behavior:smooth}
body{background:var(--paper);color:var(--ink);font:16px/1.6 var(--bf);-webkit-font-smoothing:antialiased}
img{display:block;max-width:100%%}
a{color:inherit;text-decoration:none}
.wrap{max-width:1240px;margin:0 auto;padding:0 32px}
.announce{background:var(--ink);color:var(--paper);text-align:center;font-size:13px;letter-spacing:.06em;padding:10px 16px}
.top{position:sticky;top:0;z-index:20;background:color-mix(in srgb,var(--paper) 88%%,transparent);backdrop-filter:saturate(1.4) blur(14px);-webkit-backdrop-filter:saturate(1.4) blur(14px);border-bottom:1px solid var(--line)}
.top-in{display:flex;align-items:center;justify-content:space-between;height:68px}
.logo{font-family:var(--hf);font-size:24px;font-weight:600;letter-spacing:.01em}
.nav{display:flex;gap:32px;font-size:14px;color:var(--muted)}
.nav a:hover{color:var(--ink)}
.pill{font-size:14px;font-weight:600;padding:10px 18px;border-radius:999px;background:var(--ink);color:var(--paper)}
.eyebrow{font-size:12px;letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin-bottom:14px}
h1,h2,h3{font-family:var(--hf);font-weight:500;letter-spacing:-.02em;line-height:1.06;text-wrap:balance}
.pdp{display:grid;grid-template-columns:1.12fr 1fr;gap:72px;padding-top:40px;padding-bottom:96px;align-items:start}
.gallery{position:sticky;top:96px}
.g-main{aspect-ratio:4/5;border-radius:28px;overflow:hidden;background:var(--surface)}
.g-main img{width:100%%;height:100%%;object-fit:cover}
.g-main.ph{display:flex;align-items:center;justify-content:center;text-align:center;padding:40px;color:var(--muted);background:linear-gradient(160deg,var(--surface),var(--paper))}
.thumbs{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:12px}
.thumb{border:0;padding:0;background:var(--surface);border-radius:16px;overflow:hidden;aspect-ratio:1;cursor:pointer;outline:1.5px solid transparent;outline-offset:2px;transition:outline-color .2s}
.thumb img{width:100%%;height:100%%;object-fit:cover}
.thumb.on{outline-color:var(--ink)}
.info h1{font-size:clamp(40px,4.4vw,60px);margin-bottom:16px}
.rating{display:flex;align-items:center;gap:10px;font-size:14px;color:var(--muted);margin-bottom:16px}
.stars{display:flex;gap:2px;color:var(--ink)}
.ic{width:20px;height:20px;flex:none}
.ic.star{width:16px;height:16px;fill:currentColor;stroke:none}
.st.off{opacity:.25}
.price{display:flex;align-items:baseline;gap:12px;font-size:24px;font-weight:600;margin-bottom:18px}
.price s{font-size:18px;font-weight:400;color:var(--muted)}
.price .save{font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--accent);border:1px solid currentColor;border-radius:999px;padding:3px 10px}
.lede{font-size:18px;color:var(--muted);margin-bottom:28px;max-width:34em}
.opts{display:grid;gap:10px;margin-bottom:16px}
.opt{display:flex;align-items:center;gap:14px;border:1.5px solid var(--line);background:var(--card);border-radius:18px;padding:16px 18px;cursor:pointer;transition:border-color .2s,box-shadow .2s}
.opt input{accent-color:var(--ink);width:18px;height:18px}
.opt:has(input:checked){border-color:var(--ink);box-shadow:0 0 0 1px var(--ink)}
.opt-main{flex:1;display:flex;flex-direction:column}
.opt-label{font-weight:600;display:flex;align-items:center;gap:10px}
.opt-note{font-size:13px;color:var(--muted)}
.opt-price{font-weight:600}
.badge{font-size:11px;letter-spacing:.08em;text-transform:uppercase;background:var(--accent);color:var(--on-accent);border-radius:999px;padding:3px 9px;font-weight:600}
.buy{display:block;text-align:center;background:var(--accent);color:var(--on-accent);font-weight:600;font-size:17px;padding:19px 24px;border-radius:999px;transition:transform .15s,box-shadow .2s;box-shadow:0 10px 30px -12px color-mix(in srgb,var(--accent) 70%%,transparent)}
.buy:hover{transform:translateY(-1px);box-shadow:0 16px 36px -14px color-mix(in srgb,var(--accent) 80%%,transparent)}
.buy.off{opacity:.55;pointer-events:none}
.warn{font-size:13px;color:var(--accent);margin-top:10px}
.perks{list-style:none;display:grid;gap:14px;margin:28px 0;padding:22px;border-radius:20px;background:var(--surface)}
.perks li{display:flex;gap:14px;align-items:flex-start}
.perks strong{display:block;font-size:14px}
.perks span{font-size:14px;color:var(--muted)}
.bullets{list-style:none;display:grid;gap:10px;margin-bottom:28px}
.bullets li{display:flex;gap:12px;align-items:flex-start}
.bullets .ic{color:var(--accent);margin-top:3px}
.acc{border-top:1px solid var(--line)}
.acc:last-child{border-bottom:1px solid var(--line)}
.acc summary{list-style:none;cursor:pointer;display:flex;justify-content:space-between;align-items:center;padding:20px 0;font-weight:600}
.acc summary::-webkit-details-marker{display:none}
.plus{position:relative;width:14px;height:14px}
.plus:before,.plus:after{content:"";position:absolute;left:0;top:6px;width:14px;height:1.6px;background:var(--ink);transition:transform .25s}
.plus:after{transform:rotate(90deg)}
.acc[open] .plus:after{transform:rotate(0)}
.acc-b{padding:0 0 22px;color:var(--muted)}
.acc-b p+p{margin-top:10px}
.acc-b ul{padding-left:18px}
.specs div{display:flex;justify-content:space-between;gap:20px;padding:8px 0;border-bottom:1px dashed var(--line)}
.specs dt{color:var(--muted)}
.specs dd{color:var(--ink);text-align:right}
.band{background:var(--surface);padding:96px 0}
.feats{display:grid;grid-template-columns:repeat(3,1fr);gap:48px}
.feat .num{font-family:var(--hf);font-size:15px;color:var(--accent);display:block;margin-bottom:18px}
.feat h3{font-size:30px;margin-bottom:10px}
.feat p{color:var(--muted)}
.story{display:grid;grid-template-columns:1fr 1fr;gap:72px;align-items:center;padding:110px 32px}
.story img{border-radius:28px;aspect-ratio:4/5;object-fit:cover;width:100%%}
.story h2,.sec-head h2,.faq h2{font-size:clamp(34px,3.6vw,50px);margin-bottom:18px}
.story p{color:var(--muted);font-size:18px;margin-bottom:14px;max-width:32em}
.reviews{padding:96px 32px}
.sec-head{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:32px}
.sec-head p{color:var(--muted)}
.revs{display:grid;grid-template-columns:repeat(3,1fr);gap:20px}
.rev{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:24px}
.rev blockquote{margin:12px 0;font-size:16px}
.rev figcaption{font-size:13px;color:var(--muted)}
.faq{display:grid;grid-template-columns:1fr 1.4fr;gap:72px;padding:96px 32px}
.faq p.sub{color:var(--muted)}
.cta{position:relative;overflow:hidden;background:var(--ink);color:var(--paper);text-align:center;padding:120px 32px}
.cta:before{content:"";position:absolute;left:50%%;top:100%%;width:900px;height:900px;transform:translate(-50%%,-42%%);border-radius:50%%;background:radial-gradient(circle,color-mix(in srgb,var(--accent) 70%%,transparent),color-mix(in srgb,var(--accent-2) 30%%,transparent) 45%%,transparent 70%%);filter:blur(10px);opacity:.9}
.cta>*{position:relative}
.cta h2{font-size:clamp(40px,5vw,72px);margin-bottom:16px}
.cta p{color:color-mix(in srgb,var(--paper) 70%%,transparent);margin-bottom:34px;font-size:18px}
.cta .buy{display:inline-block;padding:19px 40px}
.hero{display:grid;grid-template-columns:1fr 1.05fr;gap:64px;align-items:center;padding-top:56px;padding-bottom:96px}
.hero h1{font-size:clamp(44px,5.2vw,76px);margin-bottom:22px}
.hero .lede{font-size:20px}
.hero-img{border-radius:32px;overflow:hidden;aspect-ratio:4/5;background:var(--surface)}
.hero-img img{width:100%%;height:100%%;object-fit:cover}
.row{display:flex;gap:14px;align-items:center;flex-wrap:wrap}
.ghost{font-weight:600;padding:18px 26px;border-radius:999px;border:1.5px solid var(--line)}
.from{color:var(--muted);font-size:14px}
.doc{max-width:760px;padding:72px 32px 110px}
.doc h1{font-size:clamp(40px,5vw,64px);margin-bottom:12px}
.doc h2{font-size:26px;margin:36px 0 10px}
.doc p,.doc li{color:var(--muted);margin-bottom:10px}
.doc ul{padding-left:20px}
.doc .meta{font-size:14px}
.foot{border-top:1px solid var(--line);padding:72px 0 32px;font-size:14px}
.foot-in{display:grid;grid-template-columns:2fr 1fr 1fr 1fr;gap:40px}
.foot-in a{display:block;color:var(--muted);margin-bottom:8px}
.foot-in a.logo{color:var(--ink);margin-bottom:10px}
.foot-brand p{color:var(--muted);max-width:22em}
.foot h4{font-size:12px;letter-spacing:.14em;text-transform:uppercase;margin-bottom:14px;font-family:var(--bf)}
.foot-base{display:flex;justify-content:space-between;color:var(--muted);margin-top:56px;padding-top:24px;border-top:1px solid var(--line)}
.m-bar{display:none}
@media (max-width:900px){
  .wrap{padding:0 20px}
  .nav{display:none}
  .pdp,.hero,.story,.faq{grid-template-columns:1fr;gap:32px}
  .pdp{padding-top:20px;padding-bottom:72px}
  .hero{padding-top:28px;padding-bottom:72px}
  .story,.faq,.reviews{padding:72px 20px}
  .gallery{position:static}
  .feats,.revs{grid-template-columns:1fr;gap:32px}
  .foot-in{grid-template-columns:1fr 1fr}
  .foot-base{flex-direction:column;gap:8px}
  .m-bar{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:30;gap:12px;align-items:center;justify-content:space-between;padding:12px 16px calc(12px + env(safe-area-inset-bottom));background:var(--paper);border-top:1px solid var(--line)}
  .m-bar .buy{padding:14px 22px;font-size:15px}
  body.pdp-page{padding-bottom:84px}
}
""" % dict(c, on=on, hf=hf, bf=bf)


def product_page(brand, product, s, imgs, opts, show_compare, revs, announce, year):
    cur = s["currency"]
    copy = product.get("copy") or {}
    name = product.get("name") or "Product"
    price = num(product["price"])
    rating = ""
    if revs:
        avg = sum(r["rating"] for r in revs) / len(revs)
        rating = '<a class="rating" href="#reviews"><span class="stars">%s</span>%.1f &middot; %d review%s</a>' % (
            stars(avg), avg, len(revs), "" if len(revs) == 1 else "s")
    price_html = '<div class="price"><span>%s</span>' % esc(money(price, cur))
    if show_compare:
        was = num(product["compare_at"])
        price_html += '<s>%s</s><span class="save">Save %d%%</span>' % (esc(money(was, cur)), round((1 - price / was) * 100))
    price_html += "</div>"
    bullets = [b for b in (copy.get("bullets") or []) if not str(b).startswith("TODO")]
    bl = ('<ul class="bullets">%s</ul>' % "".join("<li>%s<span>%s</span></li>" % (icon("check"), esc(b))
                                                   for b in bullets)) if bullets else ""
    acc = accordion([
        ("Details", para(copy.get("description")) if not str(copy.get("description", "")).startswith("TODO") else ""),
        ("Specifications", specs_table(product.get("specs"))),
        ("In the box", ul([x for x in (copy.get("in_the_box") or []) if not str(x).startswith("TODO")])),
        ("Shipping & returns", "<p>%s. Tracking is emailed when it ships.</p><p>%d-day returns. "
                               '<a href="returns.html"><u>Read the returns policy</u></a>.</p>'
                               % (esc(ship_line(s)), s["returns_days"])),
    ], open_first=True)
    first = opts[0]
    story = ""
    if len(imgs) > 1:
        story = ('<section class="wrap story"><img src="images/%s" alt="%s"><div><p class="eyebrow">%s</p><h2>%s</h2>%s</div>'
                 '</section>' % (esc(imgs[1]["name"]), esc(imgs[1]["alt"] or name), esc(brand["name"]),
                                 esc(copy.get("headline") or name),
                                 para(copy.get("description")) if not str(copy.get("description", "")).startswith("TODO")
                                 else para(copy.get("subhead"))))
    faq = faq_block(copy.get("faq"))
    body = head("%s | %s" % (name, brand["name"]), copy.get("subhead") or brand.get("tagline") or name, brand, s)
    body = body.replace("<body>", '<body class="pdp-page">')
    body += header(brand, product, announce, first["link"] or "#checkout-not-connected")
    body += """<main>
<section class="wrap pdp">
  %s
  <div class="info">
    <p class="eyebrow">%s</p>
    <h1>%s</h1>
    %s
    %s
    <p class="lede">%s</p>
    %s
    %s
    %s
    %s
  </div>
</section>
%s
%s
%s
%s
<section class="cta"><h2>%s</h2><p>%s</p><a class="buy" href="%s">Buy now &middot; %s</a></section>
</main>
<div class="m-bar"><div><strong>%s</strong><div class="from">%s</div></div><a id="m-buy" class="buy" href="%s">Buy now</a></div>
""" % (gallery(imgs, name), esc(brand["name"]), esc(name), rating, price_html, esc(copy.get("subhead") or ""),
       buy_block(opts, s, name), perks(s), bl, acc,
       features_block(copy), story, reviews_block(revs),
       ('<section class="wrap faq" id="faq"><div><h2>Questions</h2><p class="sub">Anything else? Write to us.</p></div>'
        '<div>%s</div></section>' % faq) if faq else "",
       esc(brand.get("tagline") or copy.get("headline") or name), esc(ship_line(s) + "."),
       esc(first["link"] or "#checkout-not-connected"),
       esc(money(price, cur)), esc(name), esc(money(price, cur)), esc(first["link"] or "#checkout-not-connected"))
    body += footer(dict(brand, _product=name), s, year)
    body += SCRIPT + "\n"
    if s["posthog_key"]:
        body += capture("product_viewed", {"product": name, "price": price}) + "\n"
    return body + "</body>\n</html>\n"


def home_page(brand, product, s, imgs, opts, announce, year):
    cur = s["currency"]
    copy = product.get("copy") or {}
    name = product.get("name") or "Product"
    price = num(product["price"])
    hero_img = ('<div class="hero-img"><img src="images/%s" alt="%s"></div>' % (esc(imgs[0]["name"]), esc(imgs[0]["alt"] or name))
                if imgs else '<div class="hero-img g-main ph"><span>Your photo here</span></div>')
    faq = faq_block(copy.get("faq"))
    body = head("%s | %s" % (brand["name"], brand.get("tagline") or name), copy.get("subhead") or name, brand, s)
    body += header(brand, product, announce, "product.html")
    body += """<main>
<section class="wrap hero">
  <div>
    <p class="eyebrow">%s</p>
    <h1>%s</h1>
    <p class="lede">%s</p>
    <div class="row"><a class="buy" href="product.html">Shop the %s</a><span class="from">%s</span></div>
  </div>
  %s
</section>
%s
%s
<section class="cta"><h2>%s</h2><p>%s</p><a class="buy" href="product.html">Shop now</a></section>
</main>
""" % (esc(brand.get("tagline") or brand["name"]), esc(copy.get("headline") or name), esc(copy.get("subhead") or ""),
       esc(name), esc(money(price, cur)), hero_img, features_block(copy),
       ('<section class="wrap faq" id="faq"><div><h2>Questions</h2><p class="sub">Anything else? Write to us.</p></div>'
        '<div>%s</div></section>' % faq) if faq else "",
       esc(name), esc(ship_line(s)))
    body += footer(dict(brand, _product=name), s, year)
    return body + "</body>\n</html>\n"


def doc_page(brand, product, s, announce, year, title, sections, extra=""):
    body = head("%s | %s" % (title, brand["name"]), title, brand, s)
    body += header(brand, product, announce, "product.html")
    inner = "".join("<h2>%s</h2>%s" % (esc(h), b) for h, b in sections)
    body += '<main class="wrap doc"><h1>%s</h1>%s</main>\n' % (esc(title), inner)
    body += footer(dict(brand, _product=product.get("name") or "Shop"), s, year)
    return body + extra + "</body>\n</html>\n"


def policy_pages(brand, product, s, announce, year):
    store = brand["name"]
    contact = ('<p>Email <a href="mailto:%s"><u>%s</u></a>.</p>' % (esc(s["email"]), esc(s["email"]))) if s["email"] else \
        "<p>Contact email not set yet.</p>"
    analytics = ("<p>We use PostHog to understand how visitors use this site: pages viewed, clicks, and, if we "
                 "turn it on, session recordings. It sets a cookie or local storage on your device.</p>"
                 if s["posthog_key"] else "<p>This site does not use analytics.</p>")
    pages = {
        "shipping.html": ("Shipping", [
            ("When it ships", "<p>Orders ship within %d days. Then it takes %d-%d days to reach you.</p>"
                              % (s["lead"], s["transit"][0], s["transit"][1])),
            ("Tracking", "<p>We email your tracking number when your order ships.</p>"),
            ("Cost", "<p>%s</p>" % (esc("Free shipping on orders over %s. Otherwise the shipping cost is shown at "
                                         "checkout, before you pay." % money(s["free_over"], s["currency"]))
                                    if s["free_over"] > 0 else "The shipping cost is shown at checkout, before you pay.")),
            ("Questions", contact)]),
        "returns.html": ("Returns", [
            ("Your %d days" % s["returns_days"], "<p>You can start a return within %d days of delivery. Write to us "
                                                 "with your order number.</p>" % s["returns_days"]),
            ("Damaged or wrong item", "<p>Send us a photo within %d days of delivery and we will replace it or "
                                      "refund you.</p>" % s["returns_days"]),
            ("Refunds", "<p>Refunds go back to the card you paid with, through Stripe, once we have your return.</p>"),
            ("Contact", contact)]),
        "privacy.html": ("Privacy", [
            ("What we collect", "<p>Your name, email, shipping address and order. We need them to ship your order "
                                "and answer you.</p>"),
            ("Payments", "<p>Payments are handled by Stripe. We never see or store your full card number.</p>"),
            ("Analytics", analytics),
            ("Your choices", "<p>Ask us to see or delete your data at any time.</p>" + contact)]),
        "terms.html": ("Terms", [
            ("Orders", "<p>Prices are in %s and shown before you pay. Your order is confirmed when Stripe takes "
                       "the payment.</p>" % esc(s["currency"])),
            ("Delivery and returns", '<p>See <a href="shipping.html"><u>Shipping</u></a> and '
                                     '<a href="returns.html"><u>Returns</u></a>.</p>'),
            ("Contact", contact)]),
        "contact.html": ("Contact", [("Write to us", contact + "<p>We answer within two business days.</p>")]),
    }
    out = {}
    for fn, (title, sections) in pages.items():
        html_doc = doc_page(brand, product, s, announce, year, title, sections)
        out[fn] = html_doc.replace("<head>", "<head>\n  <!-- %s policy: a plain-language template. Read it, make it "
                                             "yours, have it checked. -->" % title, 1)
    thanks_extra = capture("order_completed", {"product": product.get("name") or ""}) + "\n" if s["posthog_key"] else ""
    out["thanks.html"] = doc_page(brand, product, s, announce, year, "Thank you", [
        ("Your order is in", "<p>Stripe has emailed your receipt. %s We email tracking when it ships.</p>"
                             % esc(ship_line(s) + ".")),
        ("Questions", contact)], thanks_extra)
    return out


def announcement(product, s):
    copy = product.get("copy") or {}
    if copy.get("announcement") and not str(copy["announcement"]).startswith("TODO"):
        return copy["announcement"]
    if s["free_over"] > 0:
        return "Free shipping over %s" % money(s["free_over"], s["currency"])
    b = product.get("bundle") or {}
    return b.get("label") or ""


def render(data_dir, out_dir=None, today=None):
    """Build store/site/. Returns {files, notes, problems}."""
    today = today or datetime.date.today()
    brand = read_json(os.path.join(data_dir, "brand.json"))
    if not brand:
        raise BuildError("no %s: run build.py init first" % os.path.join(data_dir, "brand.json"))
    product = read_json(os.path.join(data_dir, "product.json"))
    if not product:
        raise BuildError("no %s: run /ecom-source and /ecom-price first" % os.path.join(data_dir, "product.json"))
    cfg = read_json(os.path.join(data_dir, "config.json"), {}) or {}
    s = settings(cfg, brand)
    out_dir = out_dir or os.path.join(data_dir, "site")
    imgs, problems = images(product, data_dir)
    if problems and any("remote URL" in p for p in problems):
        raise BuildError(problems[0])
    opts = offers(product, s)
    show_compare, compare_note = compare_at_ok(product, cfg, today)
    revs = real_reviews(product)
    ann = announcement(product, s)
    year = today.year
    pages = {"index.html": home_page(brand, product, s, imgs, opts, ann, year),
             "product.html": product_page(brand, product, s, imgs, opts, show_compare, revs, ann, year),
             "style.css": css(brand)}
    pages.update(policy_pages(brand, product, s, ann, year))
    os.makedirs(out_dir, exist_ok=True)
    img_dir = os.path.join(out_dir, "images")
    if os.path.isdir(img_dir):
        shutil.rmtree(img_dir)
    os.makedirs(img_dir)
    for im in imgs:
        shutil.copyfile(im["src"], os.path.join(img_dir, im["name"]))
    for fn, text in pages.items():
        write_text(os.path.join(out_dir, fn), text)
    notes = []
    if num(product.get("compare_at")):
        notes.append("compare-at %s: %s (%s)" % (money(num(product["compare_at"]), s["currency"]),
                                                 "shown" if show_compare else "HIDDEN", compare_note))
    notes.append("rating: %s" % ("shown from %d real review%s" % (len(revs), "" if len(revs) == 1 else "s") if revs
                                 else "hidden (no real reviews yet)"))
    for o in opts:
        notes.append("checkout %s: %s" % (o["id"], link_problem(o["link"]) or "ok"))
    notes.append("analytics: %s" % ("PostHog snippet on every page, host %s, events %s"
                                    % (s["posthog_host"], ", ".join(EVENTS)) if s["posthog_key"]
                                    else "off (set growth.posthog_key in config.json)"))
    return {"out": out_dir, "files": sorted(pages) + ["images/" + im["name"] for im in imgs], "notes": notes,
            "problems": problems}


# ---------- sweep ----------

class _Text(object):
    """Visible text, alt/title/meta text, and every href/src of an HTML page."""

    def __init__(self, doc):
        doc = re.sub(r"<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->", " ", doc, flags=re.S | re.I)
        self.attrs = re.findall(r"""\b(?:alt|title|content|aria-label|placeholder)\s*=\s*["']([^"']*)["']""", doc, re.I)
        self.links = re.findall(r"""\b(?:href|src)\s*=\s*["']([^"']*)["']""", doc, re.I)
        self.text = html.unescape(" ".join([re.sub(r"<[^>]+>", " ", doc)] + self.attrs))


def words(text):
    return re.findall(r"[a-z0-9']+", str(text).lower().replace("’", "'"))


def shared_runs(text, other, n):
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


def teardown_phrases(td):
    out = list(td.get("text_sample") or [])
    if td.get("announcement"):
        out.append(td["announcement"])
    for k in ("offers", "hooks", "summary"):
        out.extend(str(x) for x in (td.get(k) or []) if isinstance(x, str))
    for ad in td.get("ads") or []:
        if isinstance(ad, dict) and ad.get("hook"):
            out.append(ad["hook"])
    return out


def sweep(site_dir, teardowns, brand=None, min_words=6):
    """Clean-room check. Returns {verdict, findings, pages, teardowns}."""
    pages = {}
    for path in sorted(glob.glob(os.path.join(site_dir, "*.html"))):
        with open(path, encoding="utf-8") as fh:
            pages[os.path.basename(path)] = _Text(fh.read())
    imgs = [os.path.basename(p) for p in glob.glob(os.path.join(site_dir, "images", "*"))]
    findings = []
    brand_name = str((brand or {}).get("name") or "").strip().lower()
    for td in teardowns:
        name = str(td.get("store") or "").strip()
        dom = domain_of(td.get("url"))
        label = name or dom or "a teardown"
        if brand_name and name and brand_name == name.lower():
            findings.append({"page": "brand.json", "kind": "name", "teardown": label,
                             "quote": name, "message": "your brand name is the studied store's name"})
        phrases = teardown_phrases(td)
        for fn, page in pages.items():
            if len(name) >= 3 and re.search(r"(?<![\w.])" + re.escape(name) + r"(?!\w)", page.text, re.I):
                findings.append({"page": fn, "kind": "name", "teardown": label, "quote": name,
                                 "message": "names the store you studied"})
            if dom:
                stem = dom.split(".")[0]
                if dom in page.text.lower() or any(dom in l.lower() for l in page.links):
                    findings.append({"page": fn, "kind": "domain", "teardown": label, "quote": dom,
                                     "message": "mentions or links to the studied store's domain"})
                elif len(stem) >= 4 and any(stem in l.lower() for l in page.links):
                    findings.append({"page": fn, "kind": "domain", "teardown": label, "quote": stem,
                                     "message": "a link or file path carries the studied store's name"})
            seen = set()
            for p in phrases:
                for run in shared_runs(page.text, p, min_words):
                    if run not in seen:
                        seen.add(run)
                        findings.append({"page": fn, "kind": "phrase", "teardown": label, "quote": run,
                                         "message": "%d words shared with their public text" % len(run.split())})
        stem = dom.split(".")[0] if dom else ""
        for im in imgs:
            low = im.lower()
            if (name and len(name) >= 3 and name.lower() in low) or (len(stem) >= 4 and stem in low):
                findings.append({"page": "images/" + im, "kind": "image", "teardown": label, "quote": im,
                                 "message": "an image file named after the studied store"})
    return {"verdict": "FAIL" if findings else "PASS", "findings": findings, "pages": sorted(pages),
            "teardowns": [str(t.get("store") or domain_of(t.get("url")) or "?") for t in teardowns],
            "min_words": min_words}


def load_teardowns(data_dir):
    out = []
    for path in sorted(glob.glob(os.path.join(data_dir, "teardown", "*.json"))):
        doc = read_json(path, {}) or {}
        out.append(doc)
    return out


def sweep_report(r):
    lines = ["SWEEP %s: %d page%s against %d teardown%s (%s), runs of %d+ words"
             % (r["verdict"], len(r["pages"]), "" if len(r["pages"]) == 1 else "s", len(r["teardowns"]),
                "" if len(r["teardowns"]) == 1 else "s", ", ".join(r["teardowns"]) or "none", r["min_words"])]
    for f in r["findings"]:
        lines.append("  FAIL %-14s %-7s %s: \"%s\" (%s)" % (f["page"], f["kind"], f["message"], f["quote"], f["teardown"]))
    if not r["teardowns"]:
        lines.append("  no store/teardown/*.json: nothing to compare against (run /ecom-spy on the store you studied)")
    return "\n".join(lines)


# ---------- check / approve ----------

def yes_line(domain):
    return "yes, publish %s" % (domain or "my site")


def check(data_dir, today=None):
    today = today or datetime.date.today()
    brand = read_json(os.path.join(data_dir, "brand.json"), {}) or {}
    product = read_json(os.path.join(data_dir, "product.json"), {}) or {}
    cfg = read_json(os.path.join(data_dir, "config.json"), {}) or {}
    s = settings(cfg, brand)
    site = os.path.join(data_dir, "site")
    items = []

    def add(level, what, detail):
        items.append({"level": level, "what": what, "detail": detail})

    missing = [f for f in SITE_FILES if not os.path.isfile(os.path.join(site, f))]
    if missing:
        add("ERROR", "site", "not built (missing %s): run build.py render" % ", ".join(missing))
    sw = sweep(site, load_teardowns(data_dir), brand)
    add("ERROR" if sw["verdict"] == "FAIL" else ("OK" if sw["teardowns"] else "WARN"), "sweep",
        "%s: %d finding%s" % (sw["verdict"], len(sw["findings"]), "" if len(sw["findings"]) == 1 else "s")
        if sw["teardowns"] else "no teardowns to compare against")
    try:
        opts = offers(product, s)
    except BuildError as e:
        opts = []
        add("ERROR", "price", str(e))
    for o in opts:
        p = link_problem(o["link"])
        add("ERROR" if p else "OK", "checkout " + o["id"], p or o["link"])
    imgs, problems = images(product, data_dir)
    for p in problems:
        add("ERROR", "images", p)
    if not imgs:
        add("ERROR", "images", "no photos of your own product yet")
    else:
        add("OK", "images", "%d of your own" % len(imgs))
    cl = load_module(COPY_PATH, "ecom_copy_lint")
    if cl and product.get("copy"):
        res = cl.lint_copy(product, today, cl.teardown_names(data_dir))
        add("ERROR" if res["errors"] else ("WARN" if res["warnings"] else "OK"), "copy",
            "%d error%s, %d warning%s (copy_lint.py lint)" % (res["errors"], "" if res["errors"] == 1 else "s",
                                                             res["warnings"], "" if res["warnings"] == 1 else "s"))
    elif not product.get("copy"):
        add("ERROR", "copy", "no copy in product.json: run /ecom-copy")
    else:
        add("WARN", "copy", "ecom-copy is not installed next to this folder: copy not linted")
    todo = [k for k, v in (product.get("copy") or {}).items() if "TODO" in json.dumps(v)]
    if todo:
        add("ERROR", "copy", "TODO left in: %s" % ", ".join(sorted(todo)))
    if num(product.get("compare_at")):
        ok, why = compare_at_ok(product, cfg, today)
        add("OK" if ok else "INFO", "compare-at", ("shown: " if ok else "hidden on the page: ") + why)
    revs = real_reviews(product)
    add("INFO", "reviews", "%d real review%s shown" % (len(revs), "" if len(revs) == 1 else "s") if revs
        else "none yet, so no stars are shown")
    add("OK" if s["email"] else "ERROR", "contact", s["email"] or "set store.email in config.json (or email in brand.json)")
    if not brand.get("domain"):
        add("ERROR", "domain", "set domain in brand.json")
    if s["posthog_key"]:
        add("OK" if s["posthog_key"].startswith("phc_") else "WARN", "analytics",
            "PostHog on (%s); events %s" % (s["posthog_host"], ", ".join(EVENTS)))
        add("WARN", "cookies", "PostHog stores an id on the visitor's device: if you sell to the EU or UK you may "
                               "need a consent banner. Ask your own lawyer.")
    else:
        add("INFO", "analytics", "off: /ecom-growth needs PostHog (set growth.posthog_key)")
    add("WARN", "policies", "shipping, returns, privacy and terms are templates: read and edit them")
    add("INFO", "after payment", "in Stripe, set each Payment Link's confirmation to redirect to https://%s/thanks.html"
        % (brand.get("domain") or "your-domain"))
    errors = sum(1 for i in items if i["level"] == "ERROR")
    return {"ready": errors == 0, "errors": errors, "items": items, "yes_line": yes_line(brand.get("domain")),
            "sweep": sw}


def site_hash(site_dir):
    h = hashlib.sha256()
    for base, _, files in sorted(os.walk(site_dir)):
        for f in sorted(files):
            if f == "launch.json":
                continue
            p = os.path.join(base, f)
            h.update(os.path.relpath(p, site_dir).encode("utf-8"))
            with open(p, "rb") as fh:
                h.update(fh.read())
    return h.hexdigest()


def approve(data_dir, said, today=None):
    today = today or datetime.date.today()
    r = check(data_dir, today)
    if not r["ready"]:
        raise BuildError("check has %d error%s: fix them first (build.py check)"
                         % (r["errors"], "" if r["errors"] == 1 else "s"))
    want = r["yes_line"]
    if " ".join(str(said).lower().split()).rstrip(".!") != want:
        raise BuildError("not a yes for this site. The yes line is exactly: \"%s\"" % want)
    site = os.path.join(data_dir, "site")
    doc = {"approved": True, "said": said, "date": today.isoformat(), "action": want, "sha256": site_hash(site)}
    write_json(os.path.join(site, "launch.json"), doc)
    return doc


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Site Builder: your own static storefront, clean-room checked.")
    ap.add_argument("--dir", default="store")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("init")
    p.add_argument("--name")
    p.add_argument("--domain")
    p.add_argument("--tagline")
    p.add_argument("--palette", default="sunset")
    p.add_argument("--accent")
    p.add_argument("--heading", default="serif")
    p.add_argument("--email")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("render")
    p.add_argument("--out")
    p = sub.add_parser("sweep")
    p.add_argument("--min-words", type=int, default=6)
    sub.add_parser("check")
    p = sub.add_parser("approve")
    p.add_argument("--yes", required=True, help="the user's words, exactly as typed")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        today = parse_date(a.today, "--today") if a.today else datetime.date.today()
        d = a.dir
        if a.cmd == "init":
            path = os.path.join(d, "brand.json")
            if os.path.exists(path) and not a.force:
                raise BuildError("%s exists: pass --force to replace it" % path)
            cfg = read_json(os.path.join(d, "config.json"), {}) or {}
            brand = make_brand(cfg, a.name, a.domain, a.tagline, a.palette, a.accent, a.heading, a.email)
            for td in load_teardowns(d):
                if str(td.get("store", "")).strip().lower() == brand["name"].lower():
                    raise BuildError("%s is the name of a store you studied: pick your own name" % brand["name"])
            write_json(path, brand)
            print(json.dumps(brand, indent=2) if a.json else
                  "Wrote %s: %s (%s), palette %s, button text %s on %s (contrast %.1f:1)."
                  % (path, brand["name"], brand["domain"] or "no domain yet", a.palette,
                     on_color(brand["colors"]["accent"], brand["colors"]["ink"]), brand["colors"]["accent"],
                     contrast(brand["colors"]["accent"], on_color(brand["colors"]["accent"], brand["colors"]["ink"]))))
            return 0
        if a.cmd == "render":
            r = render(d, a.out, today)
            if a.json:
                print(json.dumps(r, indent=2))
            else:
                print("Built %d files in %s" % (len(r["files"]), r["out"]))
                for n in r["notes"]:
                    print("  " + n)
                for p in r["problems"]:
                    print("  problem: " + p)
                print("Open %s in a browser. Next: build.py sweep, then build.py check."
                      % os.path.join(r["out"], "product.html"))
            return 0
        if a.cmd == "sweep":
            brand = read_json(os.path.join(d, "brand.json"), {}) or {}
            site = os.path.join(d, "site")
            if not os.path.isdir(site):
                raise BuildError("no %s: run build.py render first" % site)
            r = sweep(site, load_teardowns(d), brand, a.min_words)
            print(json.dumps(r, indent=2) if a.json else sweep_report(r))
            return 2 if r["verdict"] == "FAIL" else 0
        if a.cmd == "check":
            r = check(d, today)
            if a.json:
                print(json.dumps(r, indent=2))
            else:
                for i in r["items"]:
                    print("  %-5s %-16s %s" % (i["level"], i["what"], i["detail"]))
                if r["ready"]:
                    print("READY. Nothing is published until you say exactly: \"%s\"" % r["yes_line"])
                else:
                    print("NOT READY: %d error%s." % (r["errors"], "" if r["errors"] == 1 else "s"))
            return 0 if r["ready"] else 2
        if a.cmd == "approve":
            doc = approve(d, a.yes, today)
            print(json.dumps(doc, indent=2) if a.json else
                  "Approved: \"%s\" recorded on %s in %s. Upload %s to your host yourself (Netlify, Vercel, "
                  "Cloudflare Pages or GitHub Pages); this tool publishes nothing."
                  % (doc["said"], doc["date"], os.path.join(d, "site", "launch.json"), os.path.join(d, "site")))
            return 0
    except BuildError as e:
        print("build.py: %s" % e, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
