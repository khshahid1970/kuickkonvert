"""R11 additions (19 Dec 2026): one page per search intent, less repeated
text, and the 9 answers from the GSC + Google research (S1-S9).
Decided by Claude on Shahid's instruction of 19 Dec 2026 ("decisive decisions
right now ... build right now")."""
import re

import pytest

import app as kk
import config

c = kk.app.test_client()


@pytest.fixture(autouse=True, scope="module")
def _no_rate_limit():
    was = kk.limiter.enabled
    kk.limiter.enabled = False
    yield
    kk.limiter.enabled = was
    kk.limiter.reset()


def _text(path):
    r = c.get(path)
    assert r.status_code == 200, path
    h = r.get_data(as_text=True)
    m = re.search(r"<main\b.*?</main>", h, re.S).group(0)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m)).replace("&rsquo;", "’").replace("&#39;", "'").replace("&quot;", '"')


def _sitemap_paths():
    sm = c.get("/sitemap.xml").get_data(as_text=True)
    return [re.sub(r"https?://[^/]+", "", u) or "/" for u in re.findall(r"<loc>([^<]+)</loc>", sm)]


NEW = {  # S1-S9: each new sentence must appear on its own page and nowhere else
    "/tools/compress-pdf": "Can I compress a PDF that is bigger than 50 MB?",
    "/tools/excel-to-pdf": "Can I convert just one sheet of a workbook?",
    "/guides/pdf-password-protection-explained": "We don’t have a tool that removes a password from a PDF.",
    "/guides/split-and-rotate-pdf-pages": "the app probably turned only its view of the page, not the file",
    "/guides/how-to-split-pdf-files": "To cut a 10-page PDF into two parts",
    "/guides/what-happens-to-your-file": "How to check any online converter before you use it",
    "/guides/watermark-pdf-what-it-protects": "see-through letters (35% opaque)",
    "/guides/what-is-a-webp-image": "WEBP’s main drawback: why won’t it open everywhere?",
}


@pytest.mark.parametrize("path,needle", list(NEW.items()))
def test_s_answers_on_one_page_only(path, needle):
    hits = [p for p in _sitemap_paths() if needle in _text(p)]
    assert hits == [path], (needle, hits)


def test_s3_merge_faq_order():
    q = [q for q, a in config.TOOLS_BY_SLUG["merge-pdf"]["faq"]]
    assert q[0] == "Can I merge Word files or images with my PDFs?" and len(q) == 4


def test_s7_cites_fbi_source():
    g = config.GUIDES_BY_SLUG["what-happens-to-your-file"]
    sec = [s for s in g["sections"] if s["heading"] == "How to check any online converter before you use it"][0]
    assert "7 March 2025" in sec["paragraphs"][0] and "ic3.gov" in sec["paragraphs"][1]


def test_t1_video_on_tools_hub_only():
    assert 'class="kk-video-block"' not in c.get("/").get_data(as_text=True)
    assert 'class="kk-video-block"' in c.get("/tools").get_data(as_text=True)


def test_d5_new_titles_for_three_unindexed_guides():
    assert config.GUIDES_BY_SLUG["how-to-split-pdf-files"]["title"].startswith("After Splitting a PDF")
    assert config.GUIDES_BY_SLUG["reduce-pdf-size-for-email"]["title"].startswith("PDF Too Big to Email?")
    assert config.GUIDES_BY_SLUG["photos-to-one-pdf-jpg-to-pdf-tips"]["title"].startswith("Photos into One PDF for a Form")


def test_every_guide_has_a_short_link_label():
    assert all(g.get("link_label") for g in config.GUIDES)


def test_indexing_hygiene_all_pages():
    """Every sitemap page: 200, one self canonical, no noindex; every internal
    link goes to a 200 page that is in the sitemap; no sitemap page is orphaned."""
    paths = _sitemap_paths()
    assert len(paths) == 61
    linked = set()
    for p in paths:
        r = c.get(p)
        assert r.status_code == 200, p
        h = r.get_data(as_text=True)
        can = re.findall(r'<link rel="canonical" href="([^"]+)"', h)
        assert len(can) == 1 and re.sub(r"https?://[^/]+", "", can[0]) in (p, "/" if p == "/" else p), (p, can)
        assert "noindex" not in " ".join(re.findall(r'<meta name="robots" content="([^"]+)"', h)), p
        assert not r.headers.get("X-Robots-Tag"), p
        for x in re.findall(r'href="([^"#]+)', h):
            x = re.sub(r"^https?://(www\.)?kuickkonvert\.com", "", x)
            if x.startswith("/") and not x.startswith("//") and not x.startswith("/static"):
                linked.add(x)
    for x in linked:
        assert c.get(x).status_code == 200, x
        assert x.split("?")[0] in paths, x
    assert set(paths) - {"/"} <= linked


BANNED = re.compile(r"\b(secure|fast|best|100%|unlimited|guaranteed|instantly|no limits|private by design)\b", re.I)


def test_no_banned_words_in_new_text():
    for needle in NEW.values():
        assert not BANNED.search(needle)
    g = config.GUIDES_BY_SLUG["what-happens-to-your-file"]
    sec = [s for s in g["sections"] if s["heading"].startswith("How to check any online converter")][0]
    assert not BANNED.search(" ".join(sec["paragraphs"]))


def test_guides_hub_uses_labels_and_meta_not_the_guides_own_opening():
    hub = c.get("/guides").get_data(as_text=True)
    for g in config.GUIDES:
        assert g["link_label"] in hub, g["slug"]
        assert g["meta_description"].replace("’", "&rsquo;") in hub or g["meta_description"] in hub, g["slug"]
        first = re.sub(r"\[\[[^|\]]+\|([^\]]+)\]\]", r"\1", g["dek"]).split(". ")[0]
        assert first not in hub, g["slug"]
