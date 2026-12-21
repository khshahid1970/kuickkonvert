"""Release 11.1 (21 Dec 2026): checks for the 11 approved items.

Scope: claude/r11-1-candidate-list-21122026.md (project notes). Every check reads
the rendered pages through the Flask test client.
"""
import html as _html
import json
import re

import pytest

import app as kk
import config

c = kk.app.test_client()
SITE = config.SITE_URL


@pytest.fixture(autouse=True, scope="module")
def _no_limiter():
    # This module requests every page several times; the fair-use limiter is
    # switched off for it and reset afterwards (as in test_r11_release.py).
    was = kk.limiter.enabled
    kk.limiter.enabled = False
    yield
    kk.limiter.enabled = was
    kk.limiter.reset()


def _get(path, **headers):
    r = c.get(path, headers=headers or {"CF-IPCountry": "US"})
    assert r.status_code == 200, (path, r.status_code)
    return r.get_data(as_text=True)


def _main(html):
    return re.search(r"<main\b.*?</main>", html, re.S).group(0)


def _jsonld(html, typ):
    out = []
    for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        d = json.loads(b)
        for item in (d.get("@graph", [d]) if isinstance(d, dict) else d):
            if item.get("@type") == typ:
                out.append(item)
    return out


def _visible(html):
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", html)))


SITEMAP = _get("/sitemap.xml")
LASTMOD = dict(re.findall(r"<loc>(.*?)</loc><lastmod>(.*?)</lastmod>", SITEMAP))
PATHS = [u.replace(SITE, "") or "/" for u in re.findall(r"<loc>(.*?)</loc>", SITEMAP)]


def test_dates_constants():
    assert re.fullmatch(r"2026-12-\d{2}", config.R11_1_DATE)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00\+05:00", config.R11_1_DATETIME)
    assert config.R11_1_DATE >= config.R11_DATE


# ---- Item 1: Article schema on /how-we-test (schema only) -------------------
def test_how_we_test_article():
    html = _get("/how-we-test")
    arts = _jsonld(html, "Article")
    assert len(arts) == 1
    a = arts[0]
    h1 = re.search(r"<h1>(.*?)</h1>", html, re.S).group(1)
    assert a["headline"] == h1
    meta = re.search(r'<meta name="description" content="([^"]*)"', html).group(1)
    assert a["description"] == meta.replace("&#39;", "'").replace("&amp;", "&")
    assert a["datePublished"] == config.RELEASE10_DATE
    assert a["dateModified"] == config.R11_DATETIME          # schema only: the visible date stays
    assert f'Updated <time datetime="{config.R11_DATE}">' in html
    assert a["author"]["@id"] == f"{SITE}/about#shahid-iqbal"
    assert a["publisher"]["@id"] == f"{SITE}/#organization"
    assert config.R11_HOW_WE_TEST_SHOT["file"] in a["image"][0]
    assert LASTMOD[SITE + "/how-we-test"] == config.R11_DATE


# ---- Item 2: first content image not lazy (33 pages); others unchanged -------
def test_first_content_image_not_lazy():
    pages = [f"/guides/{g['slug']}" for g in config.GUIDES] + ["/how-we-test", "/about"]
    assert len(pages) == 33
    for p in pages:
        imgs = re.findall(r"<img\b[^>]*>", _main(_get(p)))
        assert imgs, p
        assert 'loading="lazy"' not in imgs[0], p
        assert 'width="' in imgs[0] and 'height="' in imgs[0] and 'alt="' in imgs[0], p
    # Tool pages keep their lazy video still (accepted, not changed).
    for t in config.TOOLS:
        imgs = re.findall(r"<img\b[^>]*>", _main(_get(f"/tools/{t['slug']}")))
        assert imgs and 'loading="lazy"' in imgs[0], t["slug"]


# ---- Item 3: Word to PDF FAQ = its own test table ----------------------------
def test_word_to_pdf_faq_matches_table():
    html = _visible(_get("/tools/word-to-pdf"))
    assert "892 words" not in html and "31.3 KB" not in html
    faq = dict(config.TOOLS_BY_SLUG["word-to-pdf"]["faq"])["Does it work the same for .doc and .docx files?"]
    for fig in ("36.1 KB", "41.2 KB", "33.5 KB", "1,052 words", "26 November 2026"):
        assert fig in faq, fig
        assert fig in html, fig
    # The table on the same page shows the same figures.
    assert "36.1 KB" in html and "33.5 KB" in html and "1,052 words selectable" in html


# ---- Item 4: links to the iPhone guide -----------------------------------------
def test_links_to_iphone_guide():
    target = f'href="/guides/{config.R11_IPHONE_GUIDE_SLUG}"'
    heic = _main(_get("/guides/what-is-a-heic-file"))
    assert target in heic and "convert a Word document to PDF on an iPhone" in heic
    lay = _main(_get("/guides/why-pdf-layout-shifts"))
    assert target in lay
    # Copilot-cited guide: body text untouched, the link sits in its Related guides block.
    body_texts = " ".join(p for s in config.GUIDES_BY_SLUG["why-pdf-layout-shifts"]["sections"]
                          for p in s.get("paragraphs", []))
    assert config.R11_IPHONE_GUIDE_SLUG not in body_texts
    assert config.RELATED_GUIDES["why-pdf-layout-shifts"][-1] == config.R11_IPHONE_GUIDE_SLUG
    assert _get(f"/guides/{config.R11_IPHONE_GUIDE_SLUG}")


# ---- Item 5: photos guide questions -------------------------------------------
def test_photos_guide_questions():
    slug = "photos-to-one-pdf-jpg-to-pdf-tips"
    html = _get(f"/guides/{slug}")
    assert "<h2>Photos into one PDF: common questions</h2>" in html
    assert "<h3>How do I reduce the size of photos in a PDF?</h3>" in html
    assert "<h3>How do I merge a lot of photos into one PDF?</h3>" in html
    vis = _visible(html)
    for fig in ("5,456 KB", "720 KB", "1600 x 1200", "50 MB"):
        assert fig in vis, fig
    assert "[[" not in vis
    assert not _jsonld(html, "FAQPage")
    assert slug not in config.P4_NO_FAQ


# ---- Item 6: Word to PDF transcript ---------------------------------------------
def test_word_to_pdf_transcript():
    html = _get("/tools/word-to-pdf")
    assert "Read the transcript" in html
    assert "Need to send a Word document as a PDF? Here are two ways." in html
    assert "deleted automatically after conversion" in config.R11_1_W2P_TRANSCRIPT
    v = _jsonld(html, "VideoObject")
    assert v and v[0].get("transcript", "").startswith("Need to send a Word document as a PDF?")
    # Only the Word to PDF C2 video gained one.
    for slug in config._R10_C2:
        if slug != "word-to-pdf":
            assert "Read the transcript" not in _get(f"/tools/{slug}"), slug


# ---- Item 7: iPhone save hint ---------------------------------------------------
def test_word_to_pdf_iphone_hint():
    vis = _visible(_get("/tools/word-to-pdf"))
    assert "tap Share, then View More, then Save to Files" in vis
    devices = config.TOOLS_BY_SLUG["word-to-pdf"]["device_steps"]["devices"]
    assert all(len(steps) == 1 for _l, steps in devices)


# ---- Item 8: watermark guide wording -------------------------------------------
def test_watermark_wording():
    vis = _visible(_get("/guides/watermark-pdf-what-it-protects"))
    assert "read instantly" not in vis and "COPY - NOT VALID read at a glance." in vis


# ---- Item 9: home test table -----------------------------------------------------
def test_home_heic_wording():
    vis = _visible(_get("/"))
    assert "an iPhone photo in HEIC" not in vis
    assert "a HEIC photo, 2,774.9 KB" in vis
    assert f'Last checked <time datetime="{config.R11_1_DATE}">{config.R11_1_DATE_TEXT}</time>' in _get("/")


# ---- Item 10: touch icons at the root -------------------------------------------
def test_apple_touch_icon_root():
    for p in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"):
        r = c.get(p)
        assert r.status_code == 200 and r.mimetype == "image/png", p
        assert r.data[:8] == b"\x89PNG\r\n\x1a\n", p
        assert "max-age=604800" in r.headers.get("Cache-Control", ""), p
    assert c.get("/apple-touch-icon-120x120.png").status_code == 404


# ---- Item 11: LaunchNest badge removed; Privacy Notice ----------------------
def test_launchnest_removed_everywhere():
    for p in PATHS:
        for hdr in ({"CF-IPCountry": "US"}, {"CF-IPCountry": "DE"}, {"CF-IPCountry": "US", "Sec-GPC": "1"}):
            html = c.get(p, headers=hdr).get_data(as_text=True)
            assert "launchnest" not in html.lower(), (p, hdr)
            assert 'class="footer-badges"' not in html, (p, hdr)
    csp = c.get("/").headers.get("Content-Security-Policy", "")
    assert "launchnest" not in csp and "img-src 'self' data: https:" in csp
    # The six "Featured on" text links stay as they were.
    home = _get("/")
    for href in ("https://www.producthunt.com/products/kuickkonvert", "https://peerpush.com/p/kuickkonvert",
                 "https://www.saashub.com/kuickkonvert", "https://peerlist.io/kuickkonvert/project/kuickkonvert",
                 "https://www.nxgntools.com/tools/kuickkonvert"):
        assert f'<a href="{href}" target="_blank" rel="noopener">' in home, href


def test_privacy_notice_wording():
    html = _get("/privacy")
    vis = _visible(html).replace("‘", "'").replace("’", "'")
    assert ("10. Third-Party Content We do not load images or other content from listing sites. "
            "The 'Featured on' links in the footer are plain text links, and nothing is requested "
            "from those sites unless you choose to open one.") in vis
    assert "the Google Ads tag is not activated, and Google's advertising consent signals" in vis
    assert f"Last updated: {config.R11_1_DATE_TEXT}" in vis
    assert LASTMOD[SITE + "/privacy"] == config.R11_1_DATE


# ---- Dates move only on pages whose content changed ----------------------------
def test_dates_move_only_on_changed_pages():
    changed = {"/", "/privacy", "/tools/word-to-pdf"} | {f"/guides/{s}" for s in config.R11_1_CHANGED_GUIDES}
    assert sorted(config.R11_1_CHANGED_GUIDES) == sorted([
        "watermark-pdf-what-it-protects", "what-is-a-heic-file", "why-pdf-layout-shifts",
        "photos-to-one-pdf-jpg-to-pdf-tips"])
    assert len(PATHS) == 61
    for p in PATHS:
        lm = LASTMOD[SITE + p]
        if p in changed:
            assert lm == config.R11_1_DATE, p
        else:
            assert lm < config.R11_1_DATE or config.R11_1_DATE == config.R11_DATE, (p, lm)
    for s in config.R11_1_CHANGED_GUIDES:
        art = _jsonld(_get(f"/guides/{s}"), "Article")[0]
        assert art["dateModified"] == config.R11_1_DATETIME, s
        assert f'Updated <time datetime="{config.R11_1_DATE}">{config.R11_1_DATE_TEXT}</time>' in _get(f"/guides/{s}"), s
