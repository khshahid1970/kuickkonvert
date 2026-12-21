"""Release 11 (fix release, 38 items; built 16 Dec 2026 from main 6aa80ad).

Item numbers are those of the R11 final master list (project notes,
claude/r11-final-master-list-14122026.md)."""
import json
import os
import re

import pytest

import app as kk
import config

c = kk.app.test_client()
SITE = config.SITE_URL


@pytest.fixture(autouse=True, scope="module")
def _no_rate_limit():
    # This module requests every page several times; the fair-use limiter is
    # switched off here and restored afterwards (same as test_release7_final_fix).
    was = kk.limiter.enabled
    kk.limiter.enabled = False
    yield
    kk.limiter.enabled = was
    kk.limiter.reset()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BANNED = ("secure", " fast", "best", "100%", "unlimited", "guaranteed", "instantly", "no limits")


def _get(path, **headers):
    r = c.get(path, headers=headers)
    assert r.status_code == 200, (path, r.status_code)
    return r.get_data(as_text=True)


def _main(html):
    return re.search(r"<main\b.*?</main>", html, re.S).group(0)


def _text(html):
    html = re.sub(r"<script\b.*?</script>", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _jsonld(html, typ):
    out = []
    for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        d = json.loads(b)
        if d.get("@type") == typ:
            out.append(d)
    return out


SITEMAP = c.get("/sitemap.xml").get_data(as_text=True)
PATHS = [u.replace(SITE, "") or "/" for u in re.findall(r"<loc>(.*?)</loc>", SITEMAP)]


# ---- Items 29, 37: sitemap and dates -------------------------------------------------
def test_sitemap_61_urls_and_dates_move_only_on_changed_pages():
    assert len(PATHS) == len(set(PATHS)) == 61
    lm = dict(re.findall(r"<loc>(.*?)</loc><lastmod>(.*?)</lastmod>", SITEMAP))
    for path in ["/", "/about", "/terms", "/guides", "/tools", "/how-we-test"] + \
            [f"/tools/{t['slug']}" for t in config.TOOLS] + [f"/guides/{g['slug']}" for g in config.GUIDES]:
        # Release 11.1: home, Word to PDF and four guides changed again.
        _r111 = (path in ("/", "/tools/word-to-pdf") or
                 path.replace("/guides/", "") in config.R11_1_CHANGED_GUIDES)
        assert lm[SITE + path] == (config.R11_1_DATE if _r111 else config.R11_DATE), path
    assert lm[SITE + "/privacy"] == config.R11_1_PRIVACY_DATE   # R11.1 item 11
    for path in ("/contact", "/link-to-us"):
        assert lm[SITE + path] == config.RELEASE10_DATE, path
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00\+05:00", config.R11_DATETIME)


def test_article_dates_iso_with_offset():
    for g in config.GUIDES:
        art = _jsonld(_get(f"/guides/{g['slug']}"), "Article")[0]
        assert art["dateModified"] == (config.R11_1_DATETIME if g["slug"] in config.R11_1_CHANGED_GUIDES
                                       else config.R11_DATETIME), g["slug"]
        if g["slug"] == config.R11_IPHONE_GUIDE_SLUG:
            assert art["datePublished"] == config.R11_DATETIME
        else:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", art["datePublished"]), g["slug"]


# ---- Items 3-7, 17, 18: head, share images, schema --------------------------------------
@pytest.mark.parametrize("path", PATHS)
def test_head_robots_og_type_and_share_image(path):
    html = _get(path)
    assert html.count('<meta name="robots" content="max-image-preview:large">') == 1, path       # item 6
    og_type = re.search(r'<meta property="og:type" content="([^"]+)">', html).group(1)
    assert og_type == ("article" if path.startswith("/guides/") else "website"), path        # item 4
    img = re.search(r'<meta property="og:image" content="([^"]+)">', html).group(1)
    tw = re.search(r'<meta name="twitter:image" content="([^"]+)">', html).group(1)
    alt = re.search(r'<meta property="og:image:alt" content="([^"]+)">', html).group(1)
    assert img == tw
    if path in config.R11_OG_IMAGES:                                                          # item 5
        assert f"/static/img/{config.R11_OG_IMAGES[path][0]}?v=" in img, path
        assert alt == config.R11_OG_IMAGES[path][1].replace("&", "&amp;")
    else:                                                                                     # item 3
        assert "/static/img/og-image.png?v=" in img, path
        assert alt == config.R11_OG_DEFAULT_ALT


def test_share_image_files():
    from PIL import Image
    files = ["og-image.png"] + [f for f, _ in config.R11_OG_IMAGES.values()]
    for f in files:
        p = os.path.join(ROOT, "static", "img", f)
        with open(p, "rb") as fh:
            data = fh.read()
        assert b"caBX" not in data and b"jumb" not in data, f       # no injected content credentials
        assert Image.open(p).size == (1200, 630), f


def test_vimeo_in_sameas_and_llms():                                                          # item 7
    org = _jsonld(_get("/"), "Organization")[0]
    assert "https://vimeo.com/kuickkonvert" in org["sameAs"] and len(org["sameAs"]) == 19
    llms = _get("/llms.txt")
    assert "- [Vimeo](https://vimeo.com/kuickkonvert): short videos of each tool" in llms
    assert f"{SITE}/guides/{config.R11_IPHONE_GUIDE_SLUG}" in llms                            # item 30
    line = [l for l in llms.splitlines() if "/tools/pdf-to-ppt)" in l][0]
    assert "exactly" not in line and "looks like the original page" in line                    # item 25 (C8)


def test_video_creator():                                                                     # item 17
    vids = _jsonld(_get("/tools/word-to-pdf"), "VideoObject")
    assert vids and all(v["creator"] == {"@id": f"{SITE}/#organization"} for v in vids)


def test_consent_banner_nosnippet(monkeypatch):                                               # item 18
    monkeypatch.setattr(kk, "official_site", lambda: True)
    html = _get("/", **{"CF-IPCountry": "DE"})
    assert '<div id="consent-banner" class="consent-banner" data-nosnippet role="dialog"' in html


def test_no_faq_howto_or_software_schema():
    for path in PATHS:
        html = _get(path)
        for t in ("FAQPage", "HowTo", "SoftwareApplication"):
            assert f'"@type": "{t}"' not in html, (path, t)


# ---- Items 1, 2, 24: /about ----------------------------------------------------------
def test_about_founder_bio_photo_and_person():
    html = _get("/about")
    person = _jsonld(html, "Person")[0]
    assert person["jobTitle"] == "Founder"
    assert person["sameAs"] == ["https://www.linkedin.com/in/shahid-iqbal-45b5965/"]
    assert "/static/img/shahid-iqbal-founder-kuickkonvert.jpg?v=" in person["image"]
    assert '<div id="shahid-iqbal" class="founder">' in html
    assert 'alt="Shahid Iqbal, founder of KuickKonvert" width="200" height="200"' in html
    t = _text(html)
    assert "founded in Islamabad, Pakistan, in August 2026 by Shahid Iqbal, who leads it as Founder." in t
    assert "Regional Head North (DGM-II) at HBL Islamic Banking" in t
    assert "he approves every tool release and reviews each guide and its test results before publication." in t
    assert "You upload from any web browser; the conversion runs on our server and the file is then deleted" in t
    assert "works in your web browser" not in t and "a production of Shahid Iqbal" not in t
    from PIL import Image
    for ext in ("jpg", "webp"):
        im = Image.open(os.path.join(ROOT, "static", "img", f"shahid-iqbal-founder-kuickkonvert.{ext}"))
        assert im.size == (398, 398) and not dict(im.getexif()), ext


# ---- Items 11, 24-28, 33-35: wording ------------------------------------------------------
@pytest.mark.parametrize("path", ["/", "/tools", "/about"] + [f"/tools/{t['slug']}" for t in config.TOOLS]
                         + [f"/guides/{g['slug']}" for g in config.GUIDES])
def test_no_measured_conversion_times(path):                                                 # item 11 (C6)
    main = _main(_get(path))
    main = re.sub(r'<p class="kk-video-kicker">.*?</p>', "", main, flags=re.S)   # video lengths stay
    t = _text(main)
    assert not re.search(r"\d+(\.\d+)? seconds?\b", t.replace("170 seconds", "")), path   # 170 s = a limit
    assert not re.search(r"\d s from upload|from upload to download", t), path


def test_wording_items():
    t = {s: _text(_main(_get(f"/tools/{s}"))) for s in ("pdf-to-ppt", "ppt-to-pdf", "webp-to-jpg", "pdf-to-word",
                                                           "pdf-to-excel", "watermark-pdf")}
    assert "exactly" not in t["pdf-to-ppt"] and "a slide that looks like the original page" in \
        config.TOOLS_BY_SLUG["pdf-to-ppt"]["meta_description"]                               # item 25
    assert "so the slides can be opened on any device, even without PowerPoint." in t["ppt-to-pdf"]   # item 35
    assert "so web pages need less data to load" in t["webp-to-jpg"] and "load faster" not in t["webp-to-jpg"]  # 26
    assert "works best" not in t["pdf-to-word"] and "works best" not in t["pdf-to-excel"]     # item 27
    assert t["pdf-to-excel"].count("gives the cleanest result") == 2
    assert t["watermark-pdf"].count("Add a watermark to a PDF online:") == 1                  # item 9
    home = _text(_main(_get("/")))
    assert "an approximate reconstruction" in home and "best-effort" not in home               # item 27
    assert "For a larger PDF, compress or split it first." in home and "comfortably" not in home   # item 28
    assert "convert HEIC, WEBP and PNG to JPG (JPEG)" in home                                  # 16 Dec request
    terms = _text(_get("/terms"))                                                              # item 33
    assert "tools that you use from any web browser; the conversion itself is done on our server" in terms
    assert f"Last updated: {config.R11_DATE_TEXT}" in terms
    docx = _text(_main(_get("/guides/docx-vs-doc")))                                           # item 34
    assert "supports most widely" in docx and "supports best" not in docx


def test_sentence_one_keywords():                                                            # item 9 (G2c-1)
    starts = {"reduce-pdf-size-for-email": "Gmail and Outlook.com stop at 25 MB of attachments",
              "submitting-coursework-as-a-pdf": "To submit coursework or an assignment as a PDF,",
              "location-data-in-photos": "Many phone photos carry hidden location data:",
              "why-pdf-layout-shifts": "When a PDF’s layout shifts after conversion, it is almost never a bug."}
    for slug, start in starts.items():
        assert config.GUIDES_BY_SLUG[slug]["dek"].startswith(start), slug


# ---- Items 12-16: PDF to Word, PNG to JPG, guides -----------------------------------------
def test_pdf_to_word_faq_and_links():                                                         # item 12
    html = _main(_get("/tools/pdf-to-word"))
    assert "<summary>How do I convert a PDF to a Word document?</summary>" in html
    for href in ('href="/tools/pdf-to-jpg">PDF to JPG</a>', 'href="/tools/split-pdf">Split PDF</a>',
                 'href="/guides/pdf-to-word-text-vs-scanned">guide on text-based and scanned PDFs</a>'):
        assert href in html, href
    assert "[[" not in html


def test_png_to_jpg_and_e3_sections():                                                        # items 14, 15
    html = _main(_get("/tools/png-to-jpg"))
    assert "<summary>Is JPG the same as JPEG?</summary>" in html and 'href="/guides/jpg-vs-jpeg"' in html
    assert "<summary>Can I choose the JPG quality or size?</summary>" in html
    assert "<h2>Can you rename a .jpeg file to .jpg?</h2>" in _get("/guides/jpg-vs-jpeg")
    assert "<h2>What happens to transparent or animated WEBP pictures?</h2>" in _get("/guides/what-is-a-webp-image")


def test_bing_meta_descriptions():                                                           # item 19
    for slug in ("docx-vs-doc", "ppt-vs-pptx"):
        d = config.GUIDES_BY_SLUG[slug]["meta_description"]
        assert 120 <= len(d) <= 160 and not any(b in d.lower() for b in BANNED), slug


def test_microsoft_links_k1_k2():                                                            # items 22, 23
    a = _get("/guides/word-to-pdf-what-carries-over")
    assert "https://support.microsoft.com/en-us/word/save-or-convert-to-pdf-on-your-mac" in a
    assert "aa183751-1f09-4b8b-88a4-099a0c7528da" not in a
    b = _get("/guides/xls-vs-xlsx")
    assert "https://support.microsoft.com/en-us/excel/use-excel-with-earlier-versions-of-excel" in b
    assert "2fd9ffcb-6fce-485b-85af-fecfd651a5ac" not in b
    assert "https://support.microsoft.com/en-us/office/vba/open-xml-formats-and-file-name-extensions" in b
    assert 'href="https://support.microsoft.com/en-us/excel/excel-specifications-and-limits"' in b   # 17 Dec, option 1
    art = _jsonld(b, "Article")[0]
    assert len(art["citation"]) == 3


# ---- Items 20, 21: iPhone guide and HEIC section ---------------------------------------------
def test_iphone_guide_and_inbound_links():
    slug = config.R11_IPHONE_GUIDE_SLUG
    html = _get(f"/guides/{slug}")
    assert "<title>How to Convert a Word Document to PDF on an iPhone | KuickKonvert</title>" in html
    assert "<h1>How to Convert a Word Document to PDF on an iPhone</h1>" in html
    t = _text(_main(html))
    for fact in ("Share, then View More, then Save to Files", "Quick Look", "No Printer Selected",
                 "Replaced by Times New Roman", "On page 1 only", "python-docx"):
        assert fact in t, fact
    assert "Word to PDF on" not in _jsonld(html, "Article")[0]["headline"]     # house rule H7
    for src in ("/guides/word-to-pdf-what-carries-over", "/tools/word-to-pdf", "/guides/docx-vs-doc"):
        assert f'href="/guides/{slug}"' in _main(_get(src)), src
    assert 'convert a Word document to PDF on an iPhone</a>' in _get("/guides/docx-vs-doc")


def test_heic_iphone_section():
    t = _text(_main(_get("/guides/what-is-a-heic-file")))
    assert "How do you upload a HEIC photo from an iPhone?" in t
    assert "Export Unmodified Original" in t and "Choose Files (not Photo Library)" in t
    assert "with the GPS location removed" in t


# ---- Items 8, 13: internal links ---------------------------------------------------------
def test_g2_and_a3_links():
    for row, kind, src, dst in config.R11_G2_LINKS:
        page = f"/tools/{src}" if kind.startswith("tool") or (kind == "text" and src in config.TOOLS_BY_SLUG) \
            else f"/guides/{src}"
        href = f'/tools/{dst}"' if dst in config.TOOLS_BY_SLUG else f'/guides/{dst}"'
        assert f'href="{href}' in _main(_get(page)), (row, src, dst)
    assert all(len(t["related"]) <= 5 for t in config.TOOLS)


# ---- Item 10: screenshots ----------------------------------------------------------------
def test_one_screenshot_per_guide_and_how_we_test():
    from PIL import Image
    assert set(config.R11_GUIDE_SHOTS) == {g["slug"] for g in config.GUIDES}
    for g in config.GUIDES:
        shot = config.R11_GUIDE_SHOTS[g["slug"]]
        main = _main(_get(f"/guides/{g['slug']}"))
        m = re.search(r'<figure class="guide-shot">\s*<img src="([^"]+)" alt="([^"]+)" width="(\d+)" height="(\d+)" '
                      r'decoding="async">', main)        # R11.1 item 2: the first image is not lazy
        assert m, g["slug"]
        assert main.index('<figure class="guide-shot">') > main.index("<h2>"), g["slug"]       # never the first element
        p = os.path.join(ROOT, "static", "img", "guides", shot["file"])
        im = Image.open(p)
        assert im.format == "WEBP" and im.size == (shot["width"], shot["height"]), g["slug"]
        assert re.fullmatch(r"[a-z0-9-]+\.webp", shot["file"]), shot["file"]
        assert len(shot["alt"]) > 40 and not any(b in shot["alt"].lower() for b in BANNED)
        art = _jsonld(_get(f"/guides/{g['slug']}"), "Article")[0]
        assert shot["file"] in art["image"][0]
    hw = _get("/how-we-test")
    # R11.1 item 2: the how-we-test screenshot is no longer lazy-loaded.
    assert config.R11_HOW_WE_TEST_SHOT["file"] in hw and 'loading="lazy"' not in hw


# ---- Item 36: HEIC Photo Library ---------------------------------------------------------
def test_heic_accept_and_already_jpg_message():
    html = _get("/tools/heic-to-jpg")
    assert 'accept="image/heic,image/heif,.heic,.heif"' in html
    assert 'data-accept=".heic,.heif"' in html
    assert "data-already-jpg=" in html and "Export Unmodified Original" in html
    other = _get("/tools/webp-to-jpg")
    assert 'accept=".webp"' in other and "data-already-jpg" not in other
    with open(os.path.join(ROOT, "static", "js", "main.js"), encoding="utf-8") as fh:
        js = fh.read()
    assert 'error_code: "already_jpg"' in js and "form.dataset.alreadyJpg" in js


# ---- Item 32: ETag ------------------------------------------------------------------------
def test_etag_304_and_variants():
    us = {"CF-IPCountry": "US"}     # no country header counts as a consent region (stricter)
    r = c.get("/guides/docx-vs-doc", headers=us)
    tag = r.headers.get("ETag")
    assert r.status_code == 200 and tag and not tag.startswith("W/")
    r2 = c.get("/guides/docx-vs-doc", headers={**us, "If-None-Match": tag})
    assert r2.status_code == 304 and r2.data == b""
    r3 = c.get("/guides/docx-vs-doc", headers={**us, "If-None-Match": "W/" + tag})
    assert r3.status_code == 304
    assert c.get("/guides/docx-vs-doc", headers={"CF-IPCountry": "DE"}).headers["ETag"] != tag
    assert c.get("/guides/docx-vs-doc", headers={**us, "Sec-GPC": "1"}).headers["ETag"] != tag
    assert c.get("/guides/jpg-vs-png", headers=us).headers["ETag"] != tag
    assert c.get("/guides/docx-vs-doc", headers={**us, "If-None-Match": '"other"'}).status_code == 200
    assert "ETag" not in c.get("/sitemap.xml").headers
    assert c.get("/no-such-page").status_code == 404
    assert "ETag" not in c.post("/convert/word-to-pdf").headers


# ---- Item B9-fix -------------------------------------------------------------------------
def test_dockerfile_worker_recycling():
    with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as fh:
        cmd = [l for l in fh.read().splitlines() if l.startswith("CMD ")][0]
    assert '"--max-requests", "2000", "--max-requests-jitter", "500"' in cmd
    assert '"--keep-alive", "120"' in cmd and '"--workers", "2"' in cmd and '"--timeout", "180"' in cmd


# ---- Banned words in R11 text ------------------------------------------------------------
def test_no_banned_words_in_new_text():
    texts = [config.R11_PDF_TO_WORD_FAQ[1], config.R11_HEIC_ALREADY_JPG, config.R11_OG_DEFAULT_ALT]
    texts += [a for _, a in config.R11_PNG_TO_JPG_FAQ]
    g = config.GUIDES_BY_SLUG[config.R11_IPHONE_GUIDE_SLUG]
    texts += [g["dek"], g["meta_description"]] + [p for s in g["sections"] for p in s.get("paragraphs", []) + (s.get("steps") or [])]
    texts += [a for _, a in config.R11_OG_IMAGES.values()]
    for t in texts:
        low = " " + t.lower()
        assert not any(b in low for b in BANNED), t[:80]
        assert "in your browser" not in low
