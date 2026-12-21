"""KuickKonvert -- free file conversion tools.

Every upload is processed in an isolated temp directory that is deleted the
moment the response has been sent (see converters.utils.job_workspace).
Nothing uploaded here is stored permanently. See PRIVACY_NOTICE.md.
"""
import os

# Added 2026-10-07: keep the number-crunching libraries (numpy's OpenBLAS,
# OpenCV used by pdf2docx) to ONE thread each. By default they start one
# thread per CPU they can see -- on Render that can be the whole host
# machine's CPU count, not our 1 CPU -- and every extra thread reserves
# memory. That reserved memory counts against the per-conversion memory cap
# (converters/isolate.py) and is the likely reason PDF to Word failed on
# Render on 7 Oct 2026 even for a 3-page file. Must run BEFORE numpy/OpenCV
# are imported (i.e. right here).
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
             "OPENCV_FOR_THREADS_NUM"):
    os.environ.setdefault(_var, "1")

import hashlib
import re
import secrets
import unicodedata
import zipfile
from urllib.parse import quote

from flask import (
    Flask, render_template, request, send_file, abort, jsonify, url_for, Response, g,
    redirect, send_from_directory,
)
from markupsafe import Markup, escape
from werkzeug.utils import secure_filename
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from config import (
    ADSENSE_SCRIPT_ENABLED, official_site, SECURITY_TXT_CONTACT, SECURITY_TXT_EXPIRES, RELEASE10_DATE,
    PRIVACY_UPDATED_TEXT, R10_DATE_TEXT, R10_TEST_DATE_TEXT, R10_PUBLISHED_TESTS, R10_GUIDE_PICKER,
    R10_SOFTWARE, R10_SAMEAS_ADD,
    PRIVACY_CONSENT_MODE_DISCLOSURE,
    TOOLS, TOOLS_BY_SLUG, CATEGORIES, MAX_CONTENT_LENGTH, ALLOWED_EXTENSIONS,
    FORMAT_BADGE_CLASS, SITE_URL, GUIDES, GUIDES_BY_SLUG, GUIDES_BY_TOOL, HOME_PILLAR_GUIDES,
    RELATED_GUIDES, HOME_LASTMOD, TOOLS_LASTMOD, RELEASE5_DATE, GUIDES_LINKS_LASTMOD, GUIDES_MARKUP_LASTMOD, STATIC_LASTMOD,
    RELEASE_DATE_TEXT, TERMS_UPDATED_TEXT, CONSENT_VERSION, CONSENT_MAX_AGE_DAYS, CONSENT_MODE_TYPE,
    ADS_DATA_REDACTION, LAUNCHNEST_CONSENT_REGIONS, UPLOAD_NOTES,
    R11_DATE, R11_DATE_TEXT, R11_DATETIME, R11_OG_IMAGES, R11_OG_DEFAULT_ALT, R11_GUIDE_SHOTS, R11_HOW_WE_TEST_SHOT,
)
from converters.utils import job_workspace, safe_name, change_ext, sweep_stale_temp
from converters.isolate import run_isolated, JobFailed, TOO_LARGE_MESSAGE, IMAGE_TOO_LARGE_MESSAGE
from converters.office import (
    ConversionError, convert_office_to_pdf, convert_pdf_to_word, convert_pdf_to_ppt,
    convert_word_format,
)
from converters.tables import convert_pdf_to_excel
from converters.images import images_to_pdf, pdf_to_images, convert_images, MAX_IMAGE_MEGAPIXELS, MAX_RENDER_PAGES
from converters.pdf_tools import MAX_WORD_PAGES  # Release 9, R9-10 (llms.txt limits line)
from converters.pdf_tools import (
    merge_pdfs, split_pdf, rotate_pdf, watermark_pdf, protect_pdf, compress_pdf,
    ensure_pdf_unlocked, check_pdf_to_word, check_pdf_page_limit, MAX_EXCEL_PAGES,
)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH

# --- Proxy awareness (added 2026-10-10, Round 1 finding F4 / closes E8) -----
# KuickKonvert runs behind Cloudflare -> Render's proxy -> gunicorn. Without
# this, Werkzeug sees Render's internal proxy address as request.remote_addr
# (always private, the same for every visitor) and the request scheme as
# http. Two problems followed:
#   1. The fair-use rate limiter, keyed on remote_addr, became ONE shared
#      counter for all visitors (confirmed by the production "proxy-shape"
#      log: remote_addr=private, cf_connecting_ip=yes). A busy minute could
#      429 everyone, including Googlebot.
#   2. A redirect built from the request scheme (e.g. collapsing the double
#      slash in /tools//word-to-pdf) returned an http:// Location, which
#      Cloudflare then had to upgrade -- an extra hop.
# ProxyFix trusts the Cloudflare+Render hops so request.scheme is https and
# request.remote_addr is the visitor. x_for=2 matches the two forwarding hops
# seen in the proxy-shape log (XFF = [client, edge]); the LIMITER itself does
# not rely on this -- it keys on CF-Connecting-IP (see _client_ip_key), which
# Cloudflare sets to the true client and strips if a client tries to spoof it.
from werkzeug.middleware.proxy_fix import ProxyFix

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=2, x_proto=1, x_host=1)
app.config["PREFERRED_URL_SCHEME"] = "https"


# --- Static files: one-year browser cache with automatic version tags -----
# Added 2026-10-08 (phone-speed fix). Every url_for('static', ...) link gets
# "?v=<first 10 characters of the file's SHA-256>". Those versioned URLs are
# sent with a one-year cache (see _cache_versioned_static below), so a
# visitor's phone keeps style.css, the JS files and the icons instead of
# re-checking them with the server on every page view (that check took
# ~230 ms per page on 8 Oct 2026). When a file changes, its hash -- and so
# its URL -- changes too, so visitors get the new file straight away.
# Requests WITHOUT ?v (old links, hard-coded paths) keep Flask's default
# "no-cache" revalidation. Conversion downloads are not static files and
# are never affected.
_STATIC_VERSIONS = {}


def _static_version(filename):
    if filename not in _STATIC_VERSIONS:
        try:
            with open(os.path.join(app.static_folder, filename), "rb") as fh:
                _STATIC_VERSIONS[filename] = hashlib.sha256(fh.read()).hexdigest()[:10]
        except OSError:
            _STATIC_VERSIONS[filename] = ""
    return _STATIC_VERSIONS[filename]


@app.url_defaults
def _add_static_version(endpoint, values):
    if endpoint == "static" and "filename" in values and "v" not in values:
        version = _static_version(values["filename"])
        if version:
            values["v"] = version


@app.after_request
def _cache_versioned_static(response):
    if (request.endpoint == "static" and request.args.get("v")
            and response.status_code in (200, 304)):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


# --- Minified style.css (R9.3, 23 Nov 2026) --------------------------------
# static/css/style.css keeps its long explanatory comments for maintainers,
# but visitors are sent a minified copy (comments and extra spaces removed),
# so website checkers no longer report "CSS not minified" and the download is
# smaller. The copy is made once per worker from the file on disk, so the
# repository needs no build step and no second file to keep in sync. Text
# inside quotes ("Segoe UI", content: "") is copied unchanged. If minifying
# fails for any reason, the original file is served as before.
_CSS_MIN_FILES = ("css/style.css",)
_CSS_MIN_CACHE = {}


def _minify_css(css):
    out = []
    i, n = 0, len(css)
    pending_space = False
    while i < n:
        ch = css[i]
        if ch in "\"'":                       # copy quoted text unchanged
            j = i + 1
            while j < n and css[j] != ch:
                j += 2 if css[j] == "\\" else 1
            if pending_space and out and out[-1] not in "{};,>:(":
                out.append(" ")
            pending_space = False
            out.append(css[i:j + 1])
            i = j + 1
            continue
        if css.startswith("/*", i):            # drop comments
            end = css.find("*/", i + 2)
            i = n if end == -1 else end + 2
            pending_space = True
            continue
        if ch.isspace():
            pending_space = True
            i += 1
            continue
        if ch in "{};,>":                      # no space needed around these
            if ch == "}" and out and out[-1] == ";":
                out.pop()                      # last ";" before "}" not needed
            out.append(ch)
            pending_space = False
            i += 1
            continue
        if pending_space and out and out[-1] not in "{};,>:":
            out.append(" ")
        pending_space = False
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _minified_static(filename):
    if filename not in _CSS_MIN_CACHE:
        try:
            with open(os.path.join(app.static_folder, filename), encoding="utf-8") as fh:
                data = _minify_css(fh.read()).encode("utf-8")
            _CSS_MIN_CACHE[filename] = (data, hashlib.sha256(data).hexdigest()[:16])
        except (OSError, UnicodeDecodeError, ValueError):
            _CSS_MIN_CACHE[filename] = None
    return _CSS_MIN_CACHE[filename]


@app.before_request
def _serve_minified_css():
    if request.endpoint != "static" or request.method not in ("GET", "HEAD"):
        return None
    filename = (request.view_args or {}).get("filename")
    if filename not in _CSS_MIN_FILES:
        return None
    cached = _minified_static(filename)
    if not cached:
        return None                            # fall back to the normal file
    data, etag = cached
    response = app.response_class(data, mimetype="text/css")
    response.set_etag(etag)
    return response.make_conditional(request)


# --- Per-request CSP nonce -------------------------------------------------
# One random, unguessable value generated fresh for every request and used to
# allow exactly one specific inline <script> block (the Google Analytics
# gtag() init snippet in base.html) through the Content-Security-Policy below,
# without resorting to the much weaker 'unsafe-inline' (which would let ANY
# inline script run, including one injected by an attacker via a bug
# elsewhere on the page). A nonce is preferred here over a CSP hash of the
# script's exact text because a hash silently breaks (fails closed -- the
# script just stops running, no error shown to visitors) the moment anyone
# edits so much as a character of that inline block and forgets to
# regenerate the hash; a nonce keeps working no matter what the script says,
# since only base.html and this header need to agree on the nonce value, not
# on the script's content.
@app.before_request
def _set_csp_nonce():
    g.csp_nonce = secrets.token_urlsafe(16)


# --- Trailing-slash addresses -> 301 to the real page ----------------------
# Added 2026-10-08. Pages live at addresses WITHOUT a trailing slash
# (/tools/word-to-pdf). A link that adds one (/tools/word-to-pdf/) used to
# get "not found"; now it is sent permanently (301) to the real page, so the
# visitor lands on it and search engines treat both as one address.
# Only GET/HEAD (uploads and forms are never redirected), only when the
# address without the slash is a real route, the query string is kept,
# and never to "//..." (a browser would read that as another website).
@app.before_request
def _redirect_trailing_slash():
    path = request.path
    if request.method not in ("GET", "HEAD") or len(path) < 2 or not path.endswith("/"):
        return None
    target = path.rstrip("/")
    if not target or target.startswith("//") or "\\" in target:
        return None
    try:
        app.create_url_adapter(request).match(target, method="GET")
    except Exception:
        return None
    query = request.query_string.decode("utf-8", "replace")
    return redirect(target + ("?" + query if query else ""), code=301)


# --- Security headers -------------------------------------------------------
# Adds the standard baseline of browser-enforced hardening headers that were
# missing as of the 2026-09-04 external audit (securityheaders.com: grade D;
# Mozilla/MDN HTTP Observatory: 45/100, grade C-) -- only
# Strict-Transport-Security was previously set. TLS/certificate configuration
# itself was already excellent (SSL Labs: A+) and is untouched by this
# change; these headers hardens what the BROWSER does with content this app
# already serves, they do not change how the app serves it.
#
# Content-Security-Policy is scoped to exactly what this site actually loads
# (verified directly against every template, 2026-09-04): its own
# same-origin CSS/JS/images, Google Tag Manager's gtag.js loader plus the one
# inline init snippet (allowed via the per-request nonce above), and
# Google Analytics' own beacon/collection endpoints. There is currently no
# other third-party script, font, iframe, or CDN asset anywhere in the
# templates. The AdSense JS connector is intentionally still commented out
# (see the long comment above the AdSense meta tag in base.html -- it was
# swapped for a script-free verification meta tag to fix a severe CLS
# regression while the account is under review) -- so no AdSense domains are
# allowed yet. When that script is restored after AdSense approval, add
# https://pagead2.googlesyndication.com and https://googleads.g.doubleclick.net
# (and any other domain Google's own AdSense integration instructions name at
# that time -- these do shift over time, so don't assume this list is still
# current) to script-src, frame-src, and connect-src below, and give the
# real <ins class="adsbygoogle"> tag a nonce or move it to a CSP-exempt path,
# the same way the analytics inline script is handled here. Re-run a header
# scan after any CSP change -- a wrong CSP fails closed (breaks the feature
# it was blocking), it does not fail open.
# 2026-09-28: Google Ads conversion tracking (AW-18473004328) added. The
# extra domains below are the ones Google's "Use a Content Security Policy"
# guide lists for Google Ads conversions and for Google Analytics 4
# (developers.google.com/tag-platform/security/guides/csp). CSP does not allow
# wildcards for top-level domains, so each country Google domain must be
# listed on its own: google.com plus the main target markets' domains
# (Pakistan, India, UK) are included. A missing TLD only drops that one
# measurement ping silently; it never breaks the site.
# 2026-10-08: subdomain wildcards (*.google.com etc.), as that guide lists for
# Google Analytics: GA4 also sends hits to analytics.google.com, which the
# www-only list blocked (console error on every page view).
# 2026-10-13: Google tag quality flagged "Urgent": img-src blocked
# https://www.google.<country> pings (Google Ads audience/remarketing pings
# are redirected to the visitor's own country Google domain). Added the
# Google domain of every country the Google Ads campaign targets. Each entry
# checked against https://www.google.com/supported_domains (187 domains in
# total; deliberately NOT all of them: that would add ~9 KB to every
# response header). To cover a new country, add its Google domain below.
_GOOGLE_COUNTRY_DOMAINS = (
    "com",     # global / United States
    "com.pk",  # Pakistan
    "co.in",   # India
    "co.uk",   # United Kingdom
    "com.bd",  # Bangladesh
    "co.id",   # Indonesia
    "com.my",  # Malaysia
    "com.ph",  # Philippines
    "lk",      # Sri Lanka
    "com.np",  # Nepal
    "ae",      # United Arab Emirates
    "com.ng",  # Nigeria
    "co.ke",   # Kenya
    "com.eg",  # Egypt
    "com.sa",  # Saudi Arabia
    "com.om",  # Oman
)
_GOOGLE_TLDS = " ".join("https://*.google." + d for d in _GOOGLE_COUNTRY_DOMAINS)
_CSP_DIRECTIVES = (
    "default-src 'self'; "
    # Release 7 (WP15): AdSense supports only strict CSP (Google AdSense Help
    # 16283098): nonce + 'strict-dynamic'. 'unsafe-inline'/https: are fallbacks
    # that CSP3 browsers ignore when a nonce/'strict-dynamic' is present.
    # Release 10 (F10-28, approved by Shahid 26 Nov 2026): 'unsafe-eval' removed.
    # Google's CSP guide (updated 10 Nov 2026) needs it only for Tag Manager
    # Custom JavaScript variables, which this site does not use. Checked in
    # Chrome on the live site 26 Nov: the Google tag made no eval/new Function
    # calls and GA4 + Ads hits were still sent. If a Google tag ever breaks,
    # put it back here first.
    "script-src 'nonce-{nonce}' 'unsafe-inline' 'strict-dynamic' https: http:; "
    "style-src 'self'; "
    "img-src 'self' data: https: https://www.googletagmanager.com https://*.google-analytics.com https://www.googleadservices.com "
    "https://googleads.g.doubleclick.net https://*.g.doubleclick.net https://pagead2.googlesyndication.com " + _GOOGLE_TLDS + "; "
    "connect-src 'self' https: https://www.googletagmanager.com https://*.google-analytics.com https://www.googleadservices.com "
    "https://googleads.g.doubleclick.net https://*.g.doubleclick.net https://pagead2.googlesyndication.com https://ad.doubleclick.net " + _GOOGLE_TLDS + "; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'; "
    "frame-src https:"
)


@app.after_request
def _set_security_headers(response):
    is_https = request.is_secure or request.headers.get("X-Forwarded-Proto", "") == "https"
    if is_https:
        # max-age is 1 year (31536000s), raised from 6 months on 10 Oct 2026
        # (review item N4/F33). includeSubDomains and preload are intentionally
        # still left off, per the original reasoning: preload is effectively
        # permanent once submitted (removal takes months across browser
        # vendors) and is a deliberate later decision, and includeSubDomains
        # would also force HTTPS on any future subdomain
        # (e.g. mail.kuickkonvert.com) whether or not it's ready for it.
        # Revisit once there's a firm reason to lock either in.
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")

    response.headers.setdefault(
        "Content-Security-Policy",
        _CSP_DIRECTIVES.format(nonce=g.get("csp_nonce", "")),
    )
    # Legacy header kept alongside frame-ancestors above: frame-ancestors is
    # the modern replacement and is what current browsers actually honor,
    # but X-Frame-Options is still what a number of external scanners and
    # older tooling check for specifically, so both are set to the same
    # same-origin-only policy rather than relying on just one.
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    # Explicitly denies browser features this site has no use for. Extend
    # this list (rather than deleting entries) if a real feature is ever
    # added that genuinely needs one of them.
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), "
        "magnetometer=(), gyroscope=(), interest-cohort=()",
    )
    return response


# --- Release 11, item 32 (B6a): ETag on HTML pages ------------------------
# Google's crawlers support ETag and Last-Modified for caching; a repeat
# request with If-None-Match gets "304 Not Modified" and no body. Rules agreed
# on 15 Dec 2026:
#  * GET/HEAD page responses (text/html, status 200) only -- never /convert,
#    uploads, downloads or static files (those keep their own caching);
#  * the ETag is NOT a hash of the body (each page carries a fresh CSP nonce),
#    but of the release (Render's RENDER_GIT_COMMIT plus the templates, app.py
#    and config.py as deployed), the URL, and the two request facts that change
#    a page (consent region, Global Privacy Control), so it changes on every
#    deploy and never serves a stale page;
#  * no Last-Modified: some pages change without a date change (head-only
#    changes), so a date would allow a stale 304. ETag alone is enough.
# Rollback: delete this after_request function.
def _r11_release_fingerprint():
    h = hashlib.sha256(os.environ.get("RENDER_GIT_COMMIT", "").encode())
    here = os.path.dirname(os.path.abspath(__file__))
    paths = [os.path.join(here, "app.py"), os.path.join(here, "config.py")]
    tdir = os.path.join(here, "templates")
    paths += sorted(os.path.join(tdir, f) for f in os.listdir(tdir))
    for p in paths:
        try:
            with open(p, "rb") as fh:
                h.update(p.encode() + b"\0" + fh.read())
        except OSError:
            pass
    return h.hexdigest()


_R11_RELEASE_FINGERPRINT = _r11_release_fingerprint()


@app.after_request
def _r11_html_etag(response):
    if (request.method not in ("GET", "HEAD") or response.status_code != 200
            or response.mimetype != "text/html" or response.direct_passthrough
            or request.endpoint in (None, "static", "convert")):
        return response
    country = (request.headers.get("CF-IPCountry") or "").upper()
    region = "c" if (country in _CONSENT_REGIONS or country in _UNKNOWN_COUNTRY) else "n"
    gpc = "g" if (request.headers.get("Sec-GPC") or "").strip() == "1" else "-"
    tag = hashlib.sha256(
        f"{_R11_RELEASE_FINGERPRINT}|{request.full_path}|{region}{gpc}".encode()).hexdigest()[:32]
    response.set_etag(tag)
    # contains_weak: a proxy (e.g. Cloudflare) may hand the tag back as W/"...".
    if request.if_none_match and request.if_none_match.contains_weak(tag):
        response.status_code = 304
        response.set_data(b"")
        response.headers.pop("Content-Length", None)
    return response


# --- Consent / CMP region detection (added 10 Oct 2026) --------------------
# PMax targets the EEA/UK/CH, so visitors from those countries are shown a
# consent banner before any ad/analytics cookies load -- and before the
# third-party LaunchNest badge, which would otherwise expose their IP (review
# finding F17). Cloudflare sets CF-IPCountry on every request; we expose a
# boolean to the templates so the banner and the tag/badge gating render only
# for those regions. Everywhere else behaviour is unchanged.
_CONSENT_REGIONS = frozenset({
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR",
    "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK",
    "SI", "ES", "SE", "IS", "LI", "NO", "GB", "CH",
    # R7-72 (11 Nov 2026; deploy only after the lawyer approves): parts of the
    # EU that have their own ISO 3166-1 codes -- Reunion, Guadeloupe,
    # Martinique, French Guiana, Mayotte, Saint-Martin (EU outermost regions)
    # and the Aland Islands (Finland).
    "RE", "GP", "MQ", "GF", "YT", "MF", "AX",
    # Final legal opinion, 12 Nov 2026 (B2): Gibraltar, plus precautionary
    # territories: Jersey, Guernsey, Isle of Man, Saint Barthelemy, Saint
    # Pierre and Miquelon, New Caledonia, French Polynesia, Wallis and Futuna,
    # French Southern and Antarctic Lands, Andorra, Monaco, San Marino and
    # Vatican City. Keep in step with the list in templates/privacy.html.
    "GI", "JE", "GG", "IM", "BL", "PM", "NC", "PF", "WF", "TF", "AD", "MC", "SM", "VA",
})
# R7-72: Cloudflare sends "XX" when it has no country data and "T1" for Tor
# (developers.cloudflare.com/fundamentals/reference/http-headers). When the
# country is unknown, use the stricter consent-region behaviour.
_UNKNOWN_COUNTRY = frozenset({"", "XX", "T1"})


@app.context_processor
def _inject_consent_required():
    country = (request.headers.get("CF-IPCountry") or "").upper()
    required = country in _CONSENT_REGIONS or country in _UNKNOWN_COUNTRY
    # Global Privacy Control (final legal opinion, 12 Nov 2026, A3): a browser
    # sending "Sec-GPC: 1" is treated as an opt-out of advertising: no AdSense
    # code, and Google advertising storage stays "denied". Analytics unchanged.
    gpc = (request.headers.get("Sec-GPC") or "").strip() == "1"
    # consent_cfg (11 Oct 2026): settings for the consent banner / consent.js,
    # see the "Consent" block in config.py. Only used when consent_required.
    return {
        "consent_required": required,
        "gpc": gpc,
        "official_site": official_site(),
        "adsense_script_enabled": ADSENSE_SCRIPT_ENABLED,
        "privacy_consent_mode_disclosure": PRIVACY_CONSENT_MODE_DISCLOSURE,
        "consent_cfg": {
            "version": CONSENT_VERSION,
            "maxAgeDays": CONSENT_MAX_AGE_DAYS,
            "mode": CONSENT_MODE_TYPE,
            "badge": LAUNCHNEST_CONSENT_REGIONS,
            "redaction": bool(ADS_DATA_REDACTION),
            # Adviser review 12 Nov 2026: the banner must honour GPC too.
            "gpc": gpc,
        } if required else None,
    }

# --- Rate limiting / abuse protection -------------------------------------
# Anonymous, no-login uploads are an obvious target for scripted abuse (mass
# automated conversions driving up compute cost, or someone hammering the
# endpoint to degrade the service for real visitors). Flask-Limiter throttles
# by client IP.
#
# PRODUCTION-GRADE CAVEAT (read before relying on this for capacity planning):
# storage defaults to in-memory, which is per-process, not shared. gunicorn
# runs 2 worker processes (see Procfile/Dockerfile), and each worker keeps
# its own counters -- so the *effective* ceiling per IP can run up to ~2x the
# configured number in the worst case (a client that gets routed roughly
# evenly across both workers). In-memory storage also resets on every
# deploy/restart and cannot coordinate across more than one dyno/instance if
# this app is ever scaled horizontally. This is a real limitation, not a
# hidden one -- it is an accepted Phase 1 trade-off (it still stops
# unthrottled scripted abuse today, and needs no new paid service), not a
# claim that this is exact, production-grade global rate limiting.
#
# To upgrade to a shared, worker-safe, restart-safe limit once Redis (or
# another supported backend -- see the Flask-Limiter docs for the current
# list) is available, set the RATE_LIMIT_STORAGE_URI environment variable,
# e.g. RATE_LIMIT_STORAGE_URI=redis://<host>:6379 -- no code change needed.
# Render offers a managed Redis add-on (a new, separate resource/cost on
# your Render account, not something this code can provision on its own).
# Leftover temp files from before the 9 Oct 2026 fix, or from a worker that
# died mid-job, are removed whenever a worker starts (gunicorn replaces each
# worker after ~200 requests, so this runs regularly). See converters/utils.py.
sweep_stale_temp()


# ---- Proxy header check (added 9 Oct 2026, forensic audit E8) ----------
# The rate limiter below keys on request.remote_addr. On Render that is
# probably Render's proxy, i.e. the same for every visitor. Before switching
# to the visitor's real address (werkzeug ProxyFix), this logs -- once per
# worker -- HOW the address reaches the app: how many X-Forwarded-For entries
# there are, which of them are private/public, and which position (if any)
# equals CF-Connecting-IP. It never logs an IP address itself.
import ipaddress as _ipaddress
_proxy_shape_logged = False


def _ip_kind(value):
    try:
        return "private" if _ipaddress.ip_address(value.strip()).is_private else "public"
    except ValueError:
        return "invalid"


@app.before_request
def _log_proxy_shape_once():
    global _proxy_shape_logged
    if _proxy_shape_logged or request.path == "/healthz":
        # /healthz: Render's internal health probe doesn't come through
        # Cloudflare, so it would log an unrepresentative shape.
        return
    _proxy_shape_logged = True
    try:
        xff = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
        cf = request.headers.get("CF-Connecting-IP", "").strip()
        cf_pos = next((str(i) for i, p in enumerate(xff) if cf and p == cf), "none")
        app.logger.warning(
            "proxy-shape: remote_addr=%s xff=[%s] cf_connecting_ip=%s cf_position=%s "
            "true_client_ip=%s x_real_ip=%s",
            _ip_kind(request.remote_addr or ""), ",".join(_ip_kind(p) for p in xff),
            "yes" if cf else "no", cf_pos,
            "yes" if request.headers.get("True-Client-IP") else "no",
            "yes" if request.headers.get("X-Real-IP") else "no",
        )
    except Exception:  # diagnostics must never break a request
        pass


def _client_ip_key():
    """Per-visitor key for the fair-use limiter (Round 1 finding F4).

    Prefers Cloudflare's CF-Connecting-IP header: Cloudflare overwrites it
    with the real connecting IP and discards any client-supplied value, so it
    cannot be spoofed to evade or poison another visitor's limit. Behind our
    Cloudflare -> Render chain this gives a reliable per-visitor counter
    instead of the single shared bucket we had when keying on the proxy
    address. Falls back to the (now ProxyFix-corrected) remote address when
    the header is absent -- e.g. a direct hit on the *.onrender.com host,
    which is not the canonical domain.
    """
    cf = request.headers.get("CF-Connecting-IP", "").strip()
    return cf or get_remote_address()


limiter = Limiter(
    _client_ip_key,
    app=app,
    default_limits=["120 per minute", "2000 per day"],
    storage_uri=os.environ.get("RATE_LIMIT_STORAGE_URI", "memory://"),
)


@app.template_global()
def obfuscated_mailto(email, label=None):
    """Renders a ready-to-use `<a href="mailto:...">label</a>` tag with both
    the href and the visible text written out as numeric HTML character
    entities (e.g. "a" -> "&#97;"). Browsers and screen readers decode these
    transparently, so the link looks and behaves exactly like a normal
    mailto link to a real visitor -- but the address never appears in the
    page's HTML source as consecutive plain-text characters, which is what
    the simple regex-based address harvesters that scrape plaintext mailto
    links look for. This is a standard, low-effort mitigation, not a claim
    of protection against a scraper that executes real JavaScript against
    the rendered DOM.
    """
    label = label or email

    def _entities(s):
        return "".join(f"&#{ord(ch)};" for ch in s)

    return Markup(f'<a href="mailto:{_entities(email)}">{_entities(label)}</a>')


# Guide text can link to a tool page with [[tool-slug|link text]] (added
# 8 Oct 2026, keyword plan Phase 2), e.g. "[[compress-pdf|PDF size
# reducer]]". Everything else in the text is HTML-escaped exactly as before,
# and an unknown slug falls back to plain text, so a typo can never produce
# a broken link or stray markup.
_TOOL_LINK_RE = re.compile(r"\[\[((?:page:|guide:)?[a-z0-9-]+)\|([^\]|]+)\]\]")
# Release 7, R7-79: [[page:privacy|text]] links to a site page. Whitelist only,
# so an unknown name still falls back to plain text.
_PAGE_LINKS = {"page:privacy": "privacy", "page:terms": "terms", "page:about": "about",
               "page:how-we-test": "how_we_test"}


@app.template_filter("tool_links")
def tool_links(text):
    parts = []
    pos = 0
    for m in _TOOL_LINK_RE.finditer(text or ""):
        parts.append(escape(text[pos:m.start()]))
        slug, label = m.group(1), m.group(2)
        if slug in TOOLS_BY_SLUG:
            parts.append(Markup('<a href="{}">{}</a>').format(
                url_for("tool_page", slug=slug), label))
        elif slug.startswith("guide:") and slug[6:] in GUIDES_BY_SLUG:
            # R7-92 (L12): [[guide:slug|label]] links to a guide.
            parts.append(Markup('<a href="{}">{}</a>').format(
                url_for("guide_page", slug=slug[6:]), label))
        elif slug in _PAGE_LINKS:
            parts.append(Markup('<a href="{}">{}</a>').format(
                url_for(_PAGE_LINKS[slug]), label))
        else:
            parts.append(escape(label))
        pos = m.end()
    parts.append(escape((text or "")[pos:]))
    return Markup("").join(parts)


@app.context_processor
def inject_videos():
    # Release 7, WP8: video data for templates/_video.html.
    import config as _cfg
    return {"videos": _cfg.VIDEOS, "video_play_label": _cfg.VIDEO_PLAY_LABEL}


@app.context_processor
def inject_site_url():
    """Makes {{ site_url }} available in every template without passing it
    from each view -- base.html uses it to build a canonical/OG URL fallback
    for any page (e.g. the 404 handler) that doesn't explicitly pass one.
    Also: release_date_text (Privacy "Last updated" / Terms "Effective
    date", from config.RELEASE_DATE) and tool_count (About page)."""
    return {"site_url": SITE_URL, "release_date_text": RELEASE_DATE_TEXT,
            "privacy_updated_text": PRIVACY_UPDATED_TEXT,
            "r10_date_text": R10_DATE_TEXT, "r10_test_date_text": R10_TEST_DATE_TEXT,
            "release10_date": RELEASE10_DATE, "r10_published_tests": R10_PUBLISHED_TESTS,
            "r10_guide_picker": R10_GUIDE_PICKER, "guides_by_slug": GUIDES_BY_SLUG,
            "r10_software": R10_SOFTWARE, "r10_sameas_add": R10_SAMEAS_ADD,
            "tool_count": len(TOOLS),
            # Release 11: the date shown on pages whose content changed in R11
            # (home, /tools, /guides, /about and the tool pages).
            "r11_date": R11_DATE, "r11_date_text": R11_DATE_TEXT,
            # Release 11.1: the home page's own date (its byline follows HOME_LASTMOD).
            "home_lastmod": HOME_LASTMOD}


_R111_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
                "August", "September", "October", "November", "December"]


@app.template_filter("nice_date")
def nice_date_filter(iso):
    """Release 11.1: "2026-12-21" -> "21 December 2026" (page bylines follow each
    page's own date, so a page changed in R11.1 shows its own day)."""
    y, m, d = str(iso)[:10].split("-")
    return f"{int(d)} {_R111_MONTHS[int(m) - 1]} {y}"


@app.context_processor
def inject_share_image():
    """Release 11, items 3 and 5 (G1, F2): the share image (og:image /
    twitter:image) and its alt text. Nine pages have their own image
    (R11_OG_IMAGES in config.py); every other page uses static/img/og-image.png."""
    path = request.path.rstrip("/") or "/"
    image, alt = R11_OG_IMAGES.get(path, ("img/og-image.png", R11_OG_DEFAULT_ALT))
    if "/" in image and not image.startswith("img/"):
        image = "img/" + image
    return {"og_image": image, "og_image_alt": alt}


@app.context_processor
def inject_csp_nonce():
    """Makes {{ csp_nonce }} available in every template -- base.html applies
    it to the one inline <script> the Content-Security-Policy header (see
    _set_security_headers above) is configured to allow by nonce."""
    return {"csp_nonce": g.get("csp_nonce", "")}


def _ext_ok(filename, allowed):
    ext = os.path.splitext(filename or "")[1].lower().lstrip(".")
    return ext in allowed


# ---- File names -------------------------------------------------------
# Two different names are used for every upload:
#   * _storage_name(): a safe ASCII name for the TEMPORARY copy on our server
#     (protects against path tricks like "../../"). It always keeps the file
#     extension, so a file named entirely in Urdu/Arabic/Hindi letters is
#     stored as "file.pdf" instead of an extension-less "pdf".
#   * _display_stem(): the user's ORIGINAL name, used for the download, so
#     "My Report (Final).pdf" comes back as "My Report (Final).pdf" (or
#     ".docx" etc. for conversions) -- not "My_Report_Final.pdf". Only
#     characters Windows/macOS forbid in file names are replaced.
_FORBIDDEN_IN_FILENAMES = set('\\/:*?"<>|')


def _storage_name(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,5}", ext):
        ext = ""
    stem = os.path.splitext(safe_name(filename))[0]
    if not stem or stem.lower() == ext.lstrip("."):
        stem = "file"
    return stem + ext


def _display_stem(filename):
    base = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = os.path.splitext(base)[0]
    stem = "".join(
        "_" if (c in _FORBIDDEN_IN_FILENAMES or ord(c) < 32) else c for c in stem
    ).strip().strip(".")
    # Release 6 (Nov 2026), D19: also at most 200 bytes in UTF-8. Most disks
    # allow 255 BYTES per file name, and an Urdu/Arabic letter takes 2 bytes
    # (Chinese 3), so 150 such letters were too long: the image tools write
    # their output under this name and failed with "couldn't be read -- it may
    # be damaged"; a downloaded file could not be saved under its full name.
    stem = stem[:150].encode("utf-8")[:200].decode("utf-8", "ignore").rstrip(" .")
    return stem or "file"


def _save_uploads(files, job_dir, allowed_exts):
    """Validate and save every uploaded file into job_dir. Returns saved paths in order."""
    if not files:
        raise ConversionError("Please choose at least one file to upload.")
    saved = []
    for f in files:
        if not f or not f.filename:
            continue
        if not _ext_ok(f.filename, allowed_exts):
            raise ConversionError(
                f"'{f.filename}' has an unsupported file type for this tool."
            )
        name = _storage_name(f.filename)
        path = os.path.join(job_dir, name)
        # avoid collisions when two uploads share a sanitized name
        i = 1
        base, ext = os.path.splitext(path)
        while os.path.exists(path):
            path = f"{base}({i}){ext}"
            i += 1
        f.save(path)
        if os.path.getsize(path) == 0:
            raise ConversionError(f"'{f.filename}' is empty.")
        if path.lower().endswith(".pdf"):
            ensure_pdf_unlocked(path, f"'{f.filename}'")
        saved.append(path)
    if not saved:
        raise ConversionError("Please choose at least one file to upload.")
    return saved


def _zip_files(paths, zip_path):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in paths:
            zf.write(p, arcname=os.path.basename(p))
    return zip_path


# ---- Per-tool handlers ------------------------------------------------
# Each handler: (files, form, job_dir) -> (output_path, download_name, mimetype)

def h_word_to_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"doc", "docx"})
    out = convert_office_to_pdf(src, job_dir)
    return out, change_ext(os.path.basename(src), "pdf"), "application/pdf"


def h_doc_to_docx(files, form, job_dir):
    # 19 Oct 2026: .doc -> .docx, .docx -> .doc (direction follows the upload).
    [src] = _save_uploads(files, job_dir, {"doc", "docx"})
    out = convert_word_format(src, job_dir)
    if out.lower().endswith(".docx"):
        return out, change_ext(os.path.basename(src), "docx"), (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
    return out, change_ext(os.path.basename(src), "doc"), "application/msword"


def h_excel_to_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"xls", "xlsx"})
    out = convert_office_to_pdf(src, job_dir)
    return out, change_ext(os.path.basename(src), "pdf"), "application/pdf"


def h_ppt_to_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"ppt", "pptx"})
    out = convert_office_to_pdf(src, job_dir)
    return out, change_ext(os.path.basename(src), "pdf"), "application/pdf"


def h_pdf_to_word(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    # Release 6 (Nov 2026): refuse at once a PDF that can't finish in time or
    # memory (too many pages, scanned, very detailed) -- see pdf_tools.py.
    check_pdf_to_word(src)
    out = convert_pdf_to_word(src, job_dir)
    return out, change_ext(os.path.basename(src), "docx"), (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )


def h_pdf_to_excel(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    check_pdf_page_limit(src, MAX_EXCEL_PAGES, "PDF to Excel")  # Release 6
    out = convert_pdf_to_excel(src, job_dir)
    return out, change_ext(os.path.basename(src), "xlsx"), (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def h_pdf_to_ppt(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    out = convert_pdf_to_ppt(src, job_dir)
    return out, change_ext(os.path.basename(src), "pptx"), (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )


def h_jpg_to_pdf(files, form, job_dir):
    # Also accepts PNG (since 8 Oct 2026), so this page can serve "image to
    # PDF" searches; images_to_pdf() already handles JPG and PNG together.
    srcs = _save_uploads(files, job_dir, {"jpg", "jpeg", "png"})
    out = os.path.join(job_dir, "converted.pdf")
    images_to_pdf(srcs, out)
    name = "images.pdf" if len(srcs) > 1 else change_ext(os.path.basename(srcs[0]), "pdf")
    return out, name, "application/pdf"


def h_png_to_pdf(files, form, job_dir):
    srcs = _save_uploads(files, job_dir, {"png"})
    out = os.path.join(job_dir, "converted.pdf")
    images_to_pdf(srcs, out)
    name = "images.pdf" if len(srcs) > 1 else change_ext(os.path.basename(srcs[0]), "pdf")
    return out, name, "application/pdf"


def h_pdf_to_jpg(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    pages = pdf_to_images(src, job_dir, fmt="jpg")
    if len(pages) == 1:
        return pages[0], change_ext(os.path.basename(src), "jpg"), "image/jpeg"
    zpath = os.path.join(job_dir, "pages.zip")
    _zip_files(pages, zpath)
    return zpath, change_ext(os.path.basename(src), "zip"), "application/zip"


def h_pdf_to_png(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    pages = pdf_to_images(src, job_dir, fmt="png")
    if len(pages) == 1:
        return pages[0], change_ext(os.path.basename(src), "png"), "image/png"
    zpath = os.path.join(job_dir, "pages.zip")
    _zip_files(pages, zpath)
    return zpath, change_ext(os.path.basename(src), "zip"), "application/zip"


def h_merge_pdf(files, form, job_dir):
    srcs = _save_uploads(files, job_dir, {"pdf"})
    if len(srcs) < 2:
        raise ConversionError("Add at least two PDFs to merge.")
    out = os.path.join(job_dir, "merged.pdf")
    merge_pdfs(srcs, out)
    return out, "merged.pdf", "application/pdf"


def h_split_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    pages = split_pdf(src, job_dir)
    if len(pages) == 1:
        return pages[0], change_ext(os.path.basename(src), "pdf"), "application/pdf"
    zpath = os.path.join(job_dir, "split-pages.zip")
    _zip_files(pages, zpath)
    return zpath, change_ext(os.path.basename(src), "zip"), "application/zip"


def h_compress_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    level = form.get("level", "ebook")
    out = os.path.join(job_dir, "compressed.pdf")
    compress_pdf(src, out, level=level)
    return out, change_ext(os.path.basename(src), "pdf"), "application/pdf"


def h_rotate_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    degrees = form.get("degrees", "90")
    try:
        degrees = int(degrees)
    except ValueError:
        raise ConversionError("Rotation must be 90, 180, or 270 degrees.")
    out = os.path.join(job_dir, "rotated.pdf")
    rotate_pdf(src, out, degrees)
    return out, change_ext(os.path.basename(src), "pdf"), "application/pdf"


def h_watermark_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    text = (form.get("text") or "").strip()
    if not text:
        raise ConversionError("Enter the text you want watermarked onto every page.")
    out = os.path.join(job_dir, "watermarked.pdf")
    watermark_pdf(src, out, text)
    return out, change_ext(os.path.basename(src), "pdf"), "application/pdf"


def h_protect_pdf(files, form, job_dir):
    [src] = _save_uploads(files, job_dir, {"pdf"})
    password = form.get("password") or ""
    out = os.path.join(job_dir, "protected.pdf")
    protect_pdf(src, out, password)
    return out, change_ext(os.path.basename(src), "pdf"), "application/pdf"


# ---- Image to image (added 9 Oct 2026) ---------------------------------
# HEIC / WEBP / PNG to JPG and JPG to PNG. Up to 20 images per conversion;
# one image downloads as itself, several come back in one ZIP. Inside the
# ZIP every image keeps the visitor's own file name (made unique if two are
# the same). converters/images.py does the actual work and enforces the
# size limits (65 MP per image, 150 MB of output per conversion).
MAX_IMAGES_PER_CONVERSION = 20
IMAGE_TO_IMAGE_SLUGS = frozenset({"heic-to-jpg", "webp-to-jpg", "png-to-jpg", "jpg-to-png"})
# Release 6 (Nov 2026), D18: every tool that takes images, for the image
# wording of the memory-cap message (converters/isolate.py).
IMAGE_INPUT_SLUGS = IMAGE_TO_IMAGE_SLUGS | {"jpg-to-pdf", "png-to-pdf"}


def _image_to_image(files, job_dir, accepted_exts, out_format, same_exts, same_label):
    picked = [f for f in files if f and f.filename]
    if len(picked) > MAX_IMAGES_PER_CONVERSION:
        raise ConversionError(
            f"You can convert up to {MAX_IMAGES_PER_CONVERSION} images at a time -- "
            f"you added {len(picked)}. Please remove some and try again."
        )
    for f in picked:
        if _ext_ok(f.filename, same_exts):
            raise ConversionError(
                f"'{f.filename}' is already a {same_label} file, so it doesn't need converting."
            )
    srcs = _save_uploads(picked, job_dir, accepted_exts)
    ext = "jpg" if out_format == "JPEG" else "png"
    names, seen = [], set()
    for f in picked:
        stem = _display_stem(f.filename)
        name, i = f"{stem}.{ext}", 1
        while name.lower() in seen:
            name, i = f"{stem} ({i}).{ext}", i + 1
        seen.add(name.lower())
        names.append(name)
    out_dir = os.path.join(job_dir, "converted")
    os.makedirs(out_dir, exist_ok=True)
    outs = convert_images(srcs, out_dir, out_format, names)
    mimetype = "image/jpeg" if ext == "jpg" else "image/png"
    if len(outs) == 1:
        return outs[0], change_ext(os.path.basename(srcs[0]), ext), mimetype
    zpath = os.path.join(job_dir, f"{ext}-images.zip")
    _zip_files(outs, zpath)
    return zpath, f"{ext}-images.zip", "application/zip"


def h_heic_to_jpg(files, form, job_dir):
    return _image_to_image(files, job_dir, {"heic", "heif"}, "JPEG", {"jpg", "jpeg"}, "JPG")


def h_webp_to_jpg(files, form, job_dir):
    return _image_to_image(files, job_dir, {"webp"}, "JPEG", {"jpg", "jpeg"}, "JPG")


def h_png_to_jpg(files, form, job_dir):
    return _image_to_image(files, job_dir, {"png"}, "JPEG", {"jpg", "jpeg"}, "JPG")


def h_jpg_to_png(files, form, job_dir):
    return _image_to_image(files, job_dir, {"jpg", "jpeg"}, "PNG", {"png"}, "PNG")


HANDLERS = {
    "word-to-pdf": h_word_to_pdf,
    "excel-to-pdf": h_excel_to_pdf,
    "ppt-to-pdf": h_ppt_to_pdf,
    "pdf-to-word": h_pdf_to_word,
    "doc-to-docx": h_doc_to_docx,
    "pdf-to-excel": h_pdf_to_excel,
    "pdf-to-ppt": h_pdf_to_ppt,
    "jpg-to-pdf": h_jpg_to_pdf,
    "png-to-pdf": h_png_to_pdf,
    "pdf-to-jpg": h_pdf_to_jpg,
    "pdf-to-png": h_pdf_to_png,
    "heic-to-jpg": h_heic_to_jpg,
    "webp-to-jpg": h_webp_to_jpg,
    "png-to-jpg": h_png_to_jpg,
    "jpg-to-png": h_jpg_to_png,
    "merge-pdf": h_merge_pdf,
    "split-pdf": h_split_pdf,
    "compress-pdf": h_compress_pdf,
    "rotate-pdf": h_rotate_pdf,
    "watermark-pdf": h_watermark_pdf,
    "protect-pdf": h_protect_pdf,
}


# ---- Routes -------------------------------------------------------------

@app.route("/")
def index():
    by_category = {c: [t for t in TOOLS if t["category"] == c] for c in CATEGORIES}
    return render_template(
        "index.html",
        categories=CATEGORIES,
        by_category=by_category,
        badge_class=FORMAT_BADGE_CLASS,
        # R7-92 (L15): the 3 pillar guides first in the home "Guides" block.
        # R11 (19 Dec 2026): the others follow in A-Z order of their link label, so the
        # home list no longer repeats the order of the /guides list.
        guides=([GUIDES_BY_SLUG[s] for s in HOME_PILLAR_GUIDES]
                + sorted((g for g in GUIDES if g["slug"] not in HOME_PILLAR_GUIDES),
                         key=lambda g: g.get("link_label", ""))),
        home_live_tests=__import__("config").HOME_LIVE_TESTS,
        tools_by_slug=TOOLS_BY_SLUG,
        canonical_url=f"{SITE_URL}/",
    )


@app.route("/tools")
def tools_index():
    # Release 5 (26 Oct 2026): hub page listing every tool (was a 404).
    by_category = {c: [t for t in TOOLS if t["category"] == c] for c in CATEGORIES}
    return render_template(
        "tools_index.html",
        categories=CATEGORIES,
        by_category=by_category,
        # Release 7: same order as the page, for the ItemList JSON-LD.
        ordered_tools=[t for c in CATEGORIES for t in by_category[c]],
        badge_class=FORMAT_BADGE_CLASS,
        canonical_url=f"{SITE_URL}/tools",
    )


@app.route("/tools/<slug>")
def tool_page(slug):
    tool = TOOLS_BY_SLUG.get(slug)
    if not tool:
        abort(404)
    accepted_formats = [ext.strip(".").upper() for ext in tool["accept"].split(",")]
    related_tools = [TOOLS_BY_SLUG[s] for s in tool.get("related", []) if s in TOOLS_BY_SLUG]
    # R11 (19 Dec 2026): the tool's hub guide stays first (R10.4 rule 4); the other guides
    # follow by the tool's place in each guide's related_tools, so the list leads with the
    # most relevant guides and no longer repeats the site-wide order of the home and /guides lists.
    import config as _cfg
    _gl = list(GUIDES_BY_TOOL.get(slug, []))
    _head = _gl[:1] if any(slug in _cl["tools"] for _cl in _cfg.R104_CLUSTERS.values()) else []
    related_guides = _head + sorted(_gl[len(_head):],
                                    key=lambda g: ((g.get("related_tools") or []).index(slug)
                                                   if slug in (g.get("related_tools") or []) else 99,
                                                   g.get("link_label", "")))
    # Upload limits shown at the upload box and checked in the browser before
    # anything is sent (Package 1, 16 Oct 2026). They mirror the server rules:
    # MAX_CONTENT_LENGTH for the whole upload, 2+ files for Merge, and the
    # 20-image cap of the image-to-image tools. The server still enforces all
    # of them; the browser check only saves a wasted upload.
    upload_rules = {
        "max_mb": MAX_CONTENT_LENGTH // (1024 * 1024),
        "min_files": 2 if slug == "merge-pdf" else 1,
        "max_files": MAX_IMAGES_PER_CONVERSION if slug in IMAGE_TO_IMAGE_SLUGS else 0,
        # Release 7, WP14 R7-64: the server's pixel limit, for the in-browser
        # downscale of an image that would otherwise be refused. HEIC is left
        # out: most browsers can't decode it, so the server decides.
        "max_mp": (MAX_IMAGE_MEGAPIXELS
                   if slug in IMAGE_INPUT_SLUGS and slug != "heic-to-jpg" else 0),
        # R7-62: what this tool refuses, said before the upload.
        "note": UPLOAD_NOTES.get(slug, ""),
    }
    return render_template(
        "tool.html",
        tool=tool,
        canonical_url=f"{SITE_URL}/tools/{slug}",
        accepted_formats=accepted_formats,
        related_tools=related_tools,
        related_guides=related_guides,
        upload_rules=upload_rules,
    )


@app.route("/guides")
def guides_index():
    return render_template(
        "guides_index.html",
        guides=GUIDES,
        canonical_url=f"{SITE_URL}/guides",
    )


@app.route("/guides/<slug>")
def guide_page(slug):
    guide = GUIDES_BY_SLUG.get(slug)
    if not guide:
        abort(404)
    related_tools = [
        TOOLS_BY_SLUG[s] for s in guide.get("related_tools", []) if s in TOOLS_BY_SLUG
    ]
    # 15 Oct 2026: guide-to-guide links (RELATED_GUIDES in config.py).
    related_guides = [GUIDES_BY_SLUG[s] for s in RELATED_GUIDES.get(slug, [])]
    return render_template(
        "guide.html",
        guide=guide,
        canonical_url=f"{SITE_URL}/guides/{slug}",
        related_tools=related_tools,
        related_guides=related_guides,
        # Release 11, item 10 (G2c-2): the guide's screenshot, if it has one.
        guide_shot=R11_GUIDE_SHOTS.get(slug),
    )


# At most this many conversions run at the same time in each gunicorn worker
# (2 workers -> 2 in total with the default of 1). Other requests wait their
# turn instead of all running at once. Added 2026-10-05 after three
# out-of-memory restarts on the 2 GB instance; default lowered from 2 to 1 on
# 2026-10-07 after two more. If the wait is too long the visitor gets a clear
# "busy" message. Can be changed with the CONVERT_SLOTS setting on Render.
# Each conversion also runs in its own memory-capped child process
# (converters/isolate.py), so one oversized file fails on its own instead of
# restarting the whole server.
import threading as _threading
_CONVERT_SLOTS = _threading.BoundedSemaphore(int(os.environ.get("CONVERT_SLOTS", "1")))

# F27 (review, 10 Oct 2026): sweep stale temp folders on a time interval too,
# not only at worker start-up, so a folder left behind by a worker that died
# mid-job is cleared without waiting for the next restart. Throttled per worker
# and fully best-effort: called at the start of each conversion, swallows any
# error, and never blocks the request (non-blocking lock).
import time as _time
_TEMP_SWEEP_SECONDS = int(os.environ.get("TEMP_SWEEP_SECONDS", "1800"))
_last_sweep_ts = _time.monotonic()
_sweep_lock = _threading.Lock()


def _maybe_sweep_temp():
    global _last_sweep_ts
    if _time.monotonic() - _last_sweep_ts < _TEMP_SWEEP_SECONDS:
        return
    if not _sweep_lock.acquire(blocking=False):
        return
    try:
        if _time.monotonic() - _last_sweep_ts >= _TEMP_SWEEP_SECONDS:
            sweep_stale_temp()
            _last_sweep_ts = _time.monotonic()
    except Exception:
        app.logger.debug("periodic temp sweep skipped", exc_info=True)
    finally:
        _sweep_lock.release()


# R10 (26 Nov 2026, approved by Shahid): a timed background clean-up as well, so a
# workspace left behind by a server process that stopped mid-job is removed within
# about 35 minutes (older than 30 minutes + at most one 5-minute timer interval),
# even when no conversion request arrives. One daemon thread per worker; any error
# is swallowed so it can never affect a request. TEMP_SWEEP_TIMER_SECONDS=0 turns it off.
_TEMP_SWEEP_TIMER_SECONDS = int(os.environ.get("TEMP_SWEEP_TIMER_SECONDS", "300"))


def _temp_sweep_timer_loop(interval, sleep=_time.sleep, max_runs=None):
    runs = 0
    while max_runs is None or runs < max_runs:
        sleep(interval)
        try:
            sweep_stale_temp()
        except Exception:
            pass
        runs += 1


def _start_temp_sweep_timer():
    if _TEMP_SWEEP_TIMER_SECONDS <= 0:
        return None
    t = _threading.Thread(target=_temp_sweep_timer_loop, args=(_TEMP_SWEEP_TIMER_SECONDS,),
                          name="kk-temp-sweep", daemon=True)
    t.start()
    return t


_temp_sweep_thread = _start_temp_sweep_timer()


# --- Machine-readable error codes (Package 1, 16 Oct 2026) -----------------
# Every failed /convert reply now carries a short, stable "code" next to the
# human "error" message, so static/js/main.js can report WHY a conversion
# failed to GA4 (as error_code) instead of lumping most failures into
# "other" (76.5% of 409 failures on 11-15 Oct 2026). The code is derived
# from the message text in one place, so none of the many raise sites in
# converters/ had to change. Codes never contain file names or content.
# Order matters: the first matching phrase wins.
_ERROR_CODE_RULES = (
    # Release 6 (Nov 2026): the PDF to Word / PDF to Excel pre-check.
    ("looks scanned", "pdf_scanned"),
    ("pages are very detailed", "pdf_too_complex"),
    ("pictures in this pdf are too big", "pdf_pictures_too_big"),
    ("too large to save as jpg", "image_too_big"),
    ("add at least two pdfs", "merge_needs_two"),
    ("usage restrictions", "pdf_restricted"),
    ("is password-protected", "pdf_locked"),
    ("no text or tables could be found", "pdf_scanned"),
    ("scanned image without extractable text", "pdf_scanned"),
    ("unsupported file type", "wrong_type"),
    ("not an image this tool can", "wrong_type"),
    ("doesn't need converting", "already_target_format"),
    ("is empty", "empty_file"),
    ("choose at least one file", "no_file"),
    ("images at a time", "too_many_files"),
    ("megapixels", "image_too_big"),
    ("too large to convert", "image_too_big"),
    ("too big to download in one go", "output_too_big"),
    ("pages at a time", "too_many_pages"),
    ("password with at least", "password_too_short"),
    ("enter the text", "missing_text"),
    ("rotation must", "bad_option"),
    ("took too long", "too_slow"),
    ("doesn't look like a valid pdf", "pdf_damaged"),
    ("could not read this pdf", "pdf_damaged"),
    ("could not open this pdf", "pdf_damaged"),
    ("could not render a page", "pdf_damaged"),
    ("has no pages", "pdf_damaged"),
    ("no pages found", "pdf_damaged"),
    ("could not convert this pdf", "pdf_damaged"),
    ("not a valid image", "image_damaged"),
    ("isn't a valid image", "image_damaged"),
    ("couldn't be read", "image_damaged"),
    ("libreoffice could not convert", "office_failed"),
    # Release 7, WP14 R7-65 (11 Nov 2026): the last messages that still
    # fell through to "other_400" (found by checking every ConversionError
    # text in converters/ and app.py against these rules).
    ("produced no output file", "office_failed"),
    ("please upload a .doc or .docx file", "wrong_type"),
    ("could not compress this pdf", "compress_failed"),
    ("could not build a pdf from these images", "images_pdf_failed"),
)


_PRECHECK_CODES = frozenset({"pdf_scanned", "pdf_too_complex", "pdf_pictures_too_big",
                             "too_many_pages"})


def _error_code(message):
    m = (message or "").lower()
    for phrase, code in _ERROR_CODE_RULES:
        if phrase in m:
            return code
    return "other_400"


@app.route("/convert/<slug>", methods=["POST"])
@limiter.limit("10 per minute; 100 per hour")
def convert(slug):
    tool = TOOLS_BY_SLUG.get(slug)
    handler = HANDLERS.get(slug)
    if not tool or not handler:
        abort(404)

    _maybe_sweep_temp()

    files = request.files.getlist("file")
    if not tool.get("multi") and len(files) > 1:
        files = files[:1]

    if not _CONVERT_SLOTS.acquire(timeout=90):
        return jsonify({"error": "The converter is busy right now. Please try again in a minute.",
                        "code": "busy"}), 503
    try:
        with job_workspace() as job_dir:
            out_path, download_name, mimetype = run_isolated(
                handler, (files, request.form, job_dir), ConversionError,
                too_large_message=(IMAGE_TOO_LARGE_MESSAGE if slug in IMAGE_INPUT_SLUGS
                                   else TOO_LARGE_MESSAGE),
            )
            # Give the download the user's original file name. Handlers build
            # download_name from the safe storage name of the first upload;
            # when that's the case, swap in the original name (keeping the
            # new extension). Fixed names like "merged.pdf" are left alone.
            first = next((f.filename for f in files if f and f.filename), None)
            if first:
                base, ext = os.path.splitext(download_name)
                if base == os.path.splitext(_storage_name(first))[0]:
                    download_name = _display_stem(first) + ext
            # send_file streams while the file exists; read fully into memory
            # first so we can safely delete the temp workspace on exit.
            with open(out_path, "rb") as fh:
                data = fh.read()
    except ConversionError as exc:
        code = _error_code(str(exc))
        if code in _PRECHECK_CODES:
            # Release 6: count the pre-check refusals (tool and code only --
            # never the file name).
            app.logger.warning("Pre-check refused %s (%s)", slug, code)
        return jsonify({"error": str(exc), "code": code}), 400
    except JobFailed as exc:
        # Memory cap or time limit hit in the child process. Logged without
        # the file name (privacy); the visitor gets a clear message.
        app.logger.warning("Conversion stopped on %s (%s)", slug, exc.detail)
        code = "server_time_limit" if "time limit" in (exc.detail or "") else "server_memory_limit"
        return jsonify({"error": str(exc), "code": code}), 413
    except Exception as exc:
        app.logger.exception("Unhandled conversion error on %s", slug)
        return jsonify({"error": "Something went wrong during conversion. Please try again.",
                        "code": "server_error"}), 500
    finally:
        _CONVERT_SLOTS.release()

    import io
    response = send_file(
        io.BytesIO(data),
        mimetype=mimetype,
        as_attachment=True,
        download_name=download_name,
    )
    # Release 6 (Nov 2026), D19: for a non-Latin name Werkzeug sends the real
    # name as filename*=UTF-8''... (what browsers and static/js/main.js use)
    # plus a plain-ASCII filename= copy for old programs -- which, for a name
    # with no Latin letters at all, was just ".docx" or spaces. Give that
    # copy a readable name instead, e.g. "pdf-to-word.docx".
    stem, ext = os.path.splitext(download_name)
    ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    if not download_name.isascii() and not ascii_stem.strip(" ._-"):
        response.headers.set(
            "Content-Disposition", "attachment",
            **{"filename": f"{slug}{ext}",
               "filename*": "UTF-8''" + quote(download_name, safe="!#$&+-.^_`|~")},
        )
    return response


@app.route("/privacy")
def privacy():
    return render_template("privacy.html", canonical_url=f"{SITE_URL}/privacy")


@app.route("/about")
def about():
    return render_template("about.html", canonical_url=f"{SITE_URL}/about")


@app.route("/contact")
def contact():
    return render_template("contact.html", canonical_url=f"{SITE_URL}/contact")


@app.route("/terms")
def terms():
    # Package 2 (24 Oct 2026): the "Last updated" line next to the effective date.
    return render_template("terms.html", canonical_url=f"{SITE_URL}/terms",
                           terms_updated_text=TERMS_UPDATED_TEXT)


# Added 2026-10-14: "Link to us" page -- ready-made text link + badge + per-tool
# link snippets, so other sites can link back to KuickKonvert easily (supports
# off-site authority/backlink building). Static content page, same shape as about.
@app.route("/link-to-us")
def link_to_us():
    return render_template("link_to_us.html", canonical_url=f"{SITE_URL}/link-to-us")


# Release 10: new trust page NEW-1 /how-we-test (test method and dated results).
# (NEW-2, the /about/shahid-iqbal author page, was dropped in Release 10.4; the
# Person @id site-wide is /about#shahid-iqbal.)
@app.route("/how-we-test")
def how_we_test():
    return render_template("how_we_test.html", canonical_url=f"{SITE_URL}/how-we-test",
                           published=RELEASE10_DATE,
                           r11_datetime=R11_DATETIME,                   # Release 11.1, item 1
                           r11_how_we_test_shot=R11_HOW_WE_TEST_SHOT)   # Release 11, item 10


# Release 10.4 (Shahid, 26 Nov 2026): the author page is dropped. The old URL
# sends a permanent redirect to /about, where "Who operates KuickKonvert?"
# names Shahid Iqbal (Person @id /about#shahid-iqbal).
@app.route("/about/shahid-iqbal")
def author_page():
    return redirect(url_for("about"), code=301)


# Added 2026-10-08: some browsers and crawlers ask for /favicon.ico directly
# (it used to return "not found"). Serve the same icon the pages declare.
@app.route("/favicon.ico")
@limiter.exempt
def favicon():
    response = send_from_directory(
        os.path.join(app.static_folder, "img"), "favicon.ico",
        mimetype="image/vnd.microsoft.icon",
    )
    response.headers["Cache-Control"] = "public, max-age=604800"
    return response


# Release 11.1, item 10: iOS and some crawlers ask for the touch icon at the site
# root even though every page declares /static/img/apple-touch-icon.png (both
# root paths returned 404 on 21 Dec 2026). Serve the same 180 x 180 PNG.
@app.route("/apple-touch-icon.png")
@app.route("/apple-touch-icon-precomposed.png")
@limiter.exempt
def apple_touch_icon():
    response = send_from_directory(
        os.path.join(app.static_folder, "img"), "apple-touch-icon.png",
        mimetype="image/png",
    )
    response.headers["Cache-Control"] = "public, max-age=604800"
    return response


# Health check for Render (added 11 Oct 2026). After deploying, set Render's
# "Health Check Path" to /healthz. Deliberately tiny: no template, no
# database, no file access -- if the worker can answer this, it is up.
# Exempt from the fair-use limiter (Render polls it often, always from the
# same internal address), never cached, kept out of search results
# (X-Robots-Tag) and out of the sitemap, and skipped by the once-per-worker
# proxy-shape log below so a health probe never becomes the logged sample.
@app.route("/healthz")
@limiter.exempt
def healthz():
    response = Response("ok", mimetype="text/plain")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


# Release 10 (F10-27): security.txt (RFC 9116) -- how to report a problem.
# Not in the sitemap. Official site only: a copy of this code must not send
# reports to KuickKonvert.
@app.route("/.well-known/security.txt")
def security_txt():
    if not official_site():
        abort(404)
    body = (
        f"Contact: {SECURITY_TXT_CONTACT}\n"
        f"Expires: {SECURITY_TXT_EXPIRES}\n"
        "Preferred-Languages: en\n"
        f"Canonical: {SITE_URL}/.well-known/security.txt\n"
        "Policy: https://github.com/khshahid1970/kuickkonvert/blob/main/SECURITY.md\n"
    )
    return Response(body, mimetype="text/plain")


@app.route("/robots.txt")
def robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /convert/\n"
        f"\nSitemap: {SITE_URL}/sitemap.xml\n"
    )
    return Response(body, mimetype="text/plain")


# llms.txt (https://llmstxt.org) -- a short, structured map of the site for AI
# assistants and crawlers. Built from the same TOOLS/GUIDES lists that drive the
# homepage and sitemap, so new tools and guides appear here automatically. It is
# a convenience for AI agents only; it is NOT required by, and plays no part in,
# Google/Bing indexing. Served as plain text (Markdown body) at the site root.
@app.route("/llms.txt")
def llms_txt():
    # Release 7: adds a key-facts block, alternate names, a one-line note for
    # every link (the page's own meta description) and the video channel.
    # Every fact here must match the live site; do not add numbers for the
    # fair-use limits.
    n = len(TOOLS)
    lines = [
        "# KuickKonvert",
        "",
        f"> KuickKonvert offers {n} free online file-conversion tools for Word, "
        "Excel, PowerPoint, images and PDFs. No sign-up. Files are processed on "
        "our servers and deleted automatically after conversion.",
        "",
        f"Website: {SITE_URL}/ (also written as Kuick Konvert or kuickkonvert.com).",
        "",
        "Key facts:",
        "",
        "- Price: free, with no account or sign-up.",
        "- Upload size: up to 50 MB per upload (all files together); fair-use limits apply.",
        # Release 9, R9-10 (21 Nov 2026): the per-tool limits, from the same
        # constants the converters enforce.
        f"- Limits: HEIC to JPG, WEBP to JPG, PNG to JPG and JPG to PNG take up to {MAX_IMAGES_PER_CONVERSION} images at a time, each up to "
        f"{MAX_IMAGE_MEGAPIXELS} megapixels; PDF to JPG, PDF to PNG and PDF to PPT convert up to "
        f"{MAX_RENDER_PAGES} pages at a time; PDF to Word and PDF to Excel up to {MAX_WORD_PAGES} pages; "
        "password-protected PDFs must be unlocked first.",
        "- Your files: deleted automatically after conversion.",
        "- Watermark: none is added to converted files. The Watermark PDF tool adds only the text you type.",
        "- Not offered: OCR, PDF editing, e-signatures, removing PDF passwords, audio or video conversion.",
        "- Language: English.",
    ]
    # llmstxt.org format: only H2 file-list sections after the summary, each
    # line a Markdown link (checked with the SEO suite's llms.txt validator).
    headings = {"Documents": "Document converters", "Images": "Image converters", "PDF Tools": "PDF tools"}
    categories = []
    for t in TOOLS:
        cat = t.get("category") or "Tools"
        if cat not in categories:
            categories.append(cat)
    for cat in categories:
        lines.append("")
        lines.append(f"## {headings.get(cat, cat)}")
        lines.append("")
        for t in TOOLS:
            if (t.get("category") or "Tools") == cat:
                lines.append(f"- [{t['name']}]({SITE_URL}/tools/{t['slug']}): {t['meta_description']}")
    lines.append(f"- [All tools on one page]({SITE_URL}/tools): every tool in one table")
    lines.append("")
    lines.append("## Guides")
    lines.append("")
    for g in GUIDES:
        lines.append(f"- [{g['title']}]({SITE_URL}/guides/{g['slug']}): {g['meta_description']}")
    lines.append("")
    lines.append("## Key pages")
    lines.append("")
    lines.append(f"- [About]({SITE_URL}/about): who runs KuickKonvert and how we test")
    lines.append(f"- [Privacy notice]({SITE_URL}/privacy): what we log, cookies, videos and your choices")
    lines.append(f"- [Terms of Service]({SITE_URL}/terms): rules for using the tools")
    lines.append(f"- [Contact]({SITE_URL}/contact): how to reach us")
    # Release 10, F10-26: the two new pages, the guides list, the link page and the blog.
    lines.append(f"- [How we test]({SITE_URL}/how-we-test): our test method and dated results, with Zenodo test data")
    lines.append(f"- [All guides]({SITE_URL}/guides): every guide on one page, with a pick-a-guide table")
    lines.append(f"- [Link to KuickKonvert]({SITE_URL}/link-to-us): ready-made text links and a badge")
    lines.append("- [KuickKonvert Engineering blog](https://blog.kuickkonvert.com): technical notes and test write-ups")
    lines.append("")
    lines.append("## Optional")
    lines.append("")
    lines.append("- [YouTube channel](https://www.youtube.com/channel/UCVAlDJfAlJeNjm9vnNbVSbg): short videos for each tool")
    # Release 11, item 7 (V1): the same videos on Vimeo.
    lines.append("- [Vimeo](https://vimeo.com/kuickkonvert): short videos of each tool")
    lines.append("- [KuickKonvert blog](https://kuickkonvert.blogspot.com/): practical how-to posts")
    lines.append("")
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


@app.route("/ads.txt")
def ads_txt():
    # Required by Google AdSense so ad exchanges can confirm KuickKonvert is
    # an authorized seller of its own ad inventory. Format and the trailing
    # certification ID (f08c47fec0942fa0) are Google's fixed standard for
    # every AdSense publisher -- verified against Google's own AdSense Help
    # documentation on 2026-08-29, not something specific to this site.
    # Release 10 (R-2): only the official site is an authorized seller.
    if not official_site():
        abort(404)
    body = "google.com, pub-2468332370767807, DIRECT, f08c47fec0942fa0\n"
    return Response(body, mimetype="text/plain")


# IndexNow (https://www.indexnow.org) lets Bing, Yandex, Seznam and Naver
# learn about new or changed pages straight away. The protocol requires a key
# file at the site root: /<key>.txt whose only content is the key itself.
# This key is PUBLIC by design (search engines fetch it to confirm the site
# owner) -- it is not a password. Google does not use IndexNow.
INDEXNOW_KEY = "2408c240ba6c3916f8e395b4fdafec43"


@app.route(f"/{INDEXNOW_KEY}.txt")
def indexnow_key():
    return Response(INDEXNOW_KEY, mimetype="text/plain")


# Yandex Webmaster site-ownership check. Yandex asks for this exact file at
# the site root (HTML-file verification method). Keep it live so the site
# stays verified in Yandex Webmaster -- do not delete this route.
YANDEX_VERIFICATION_FILE = "yandex_1756538b996a2a41.html"
YANDEX_VERIFICATION_BODY = (
    "<html>\n"
    "    <head>\n"
    '        <meta http-equiv="Content-Type" content="text/html; charset=UTF-8">\n'
    "    </head>\n"
    "    <body>Verification: 1756538b996a2a41</body>\n"
    "</html>\n"
)


@app.route(f"/{YANDEX_VERIFICATION_FILE}")
def yandex_verification():
    return Response(YANDEX_VERIFICATION_BODY, mimetype="text/html")


@app.route("/sitemap.xml")
def sitemap_xml():
    # Static pages plus every tool page, generated from the same TOOLS list
    # that drives the homepage grid, so a new tool is picked up automatically.
    # <lastmod> is only included where there is a genuinely accurate date.
    # Google uses <lastmod> only when it is "consistently and verifiably
    # accurate", so a page with no known date is listed without one rather
    # than guessed.
    #   * privacy, about, contact, terms and the guides list: STATIC_LASTMOD
    #     in config.py (since 8 Oct 2026);
    #   * home page and tool pages: HOME_LASTMOD / TOOLS_LASTMOD in config.py
    #     (since 8 Oct 2026), or a tool's own "lastmod" key;
    #   * guides: the latest of the guide's own "updated"/"published" date
    #     and GUIDES_LINKS_LASTMOD (the last time links were added to every
    #     guide -- Google counts new links as a significant change, but they
    #     don't warrant a visible "Updated" date on the page) and
    #     GUIDES_MARKUP_LASTMOD (the last change to every guide's structured
    #     data -- also significant, also not a visible "Updated" date).
    # When a page changes significantly, bump the matching date in config.py
    # (for a guide's own text, add/refresh its "updated": "YYYY-MM-DD").
    entries = [
        (f"{SITE_URL}/", HOME_LASTMOD),
        (f"{SITE_URL}/privacy", STATIC_LASTMOD.get("privacy")),
        (f"{SITE_URL}/about", STATIC_LASTMOD.get("about")),
        (f"{SITE_URL}/contact", STATIC_LASTMOD.get("contact")),
        (f"{SITE_URL}/terms", STATIC_LASTMOD.get("terms")),
        (f"{SITE_URL}/guides", STATIC_LASTMOD.get("guides")),
        (f"{SITE_URL}/link-to-us", STATIC_LASTMOD.get("link-to-us")),
        (f"{SITE_URL}/tools", STATIC_LASTMOD.get("tools")),
        # Release 10 (F10-53): the 2 new pages.
        (f"{SITE_URL}/how-we-test", STATIC_LASTMOD.get("how-we-test")),
    ]
    entries += [
        # Release 5 (26 Oct 2026) changed every tool page (privacy line), so
        # no tool page is older than RELEASE5_DATE.
        (f"{SITE_URL}/tools/{t['slug']}", max(t.get("lastmod") or TOOLS_LASTMOD, RELEASE5_DATE))
        for t in TOOLS
    ]
    entries += [
        (f"{SITE_URL}/guides/{g['slug']}",
         max(d for d in (g.get("updated"), g.get("published"), GUIDES_LINKS_LASTMOD,
                         GUIDES_MARKUP_LASTMOD) if d))
        for g in GUIDES
    ]

    body = ['<?xml version="1.0" encoding="UTF-8"?>']
    body.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    for loc, lastmod in entries:
        if lastmod:
            body.append(f"  <url><loc>{loc}</loc><lastmod>{lastmod}</lastmod></url>")
        else:
            body.append(f"  <url><loc>{loc}</loc></url>")
    body.append("</urlset>")
    return Response("\n".join(body), mimetype="application/xml")


@app.errorhandler(404)
def not_found(e):
    # is_error_page: base.html then leaves out the canonical/og:url tags.
    return render_template("404.html", is_error_page=True), 404


@app.errorhandler(413)
def too_large(e):
    return jsonify({"error": "File is too large. Please upload a smaller file.",
                    "code": "file_too_large"}), 413


@app.errorhandler(429)
def rate_limited(e):
    return jsonify({"error": "Too many requests -- please wait a moment and try again.",
                    "code": "rate_limited"}), 429


@app.errorhandler(500)
def server_error(e):
    return render_template("500.html", is_error_page=True), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
