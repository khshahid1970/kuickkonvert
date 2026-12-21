"""R11 P2 and P4 (decided by Shahid on 19 Dec 2026).

P2: "every page under 15%. Yes" -- repeated text, measured the same way as the
    R11 research: visible text split into sentences; a sentence found on 30% or
    more of the sitemap pages counts as site template and is left out; a page's
    figure is the share of its remaining 6-word runs that also appear on any
    other sitemap page.
P4: "guide format. Yes change without compromising SEO Keywords in Heading,
    subheading, meta tags and first two sentences" -- an "In short" box, H3
    sub-headings in long sections and a visible questions block from Google's
    "People also ask", with no FAQPage schema.
"""
import collections
import re
from html import unescape
from html.parser import HTMLParser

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


def _paths():
    sm = c.get("/sitemap.xml").get_data(as_text=True)
    return [re.sub(r"https?://[^/]+", "", u) or "/" for u in re.findall(r"<loc>([^<]+)</loc>", sm)]


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self._skip, self._body = [], 0, False

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self._body = True
        if tag in self.SKIP:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._body and not self._skip and data.strip():
            self.out.append(data.strip())


def _segments(html):
    p = _Text()
    p.feed(html)
    out = []
    for node in p.out:
        for line in node.split("\n"):
            for s in re.split(r"(?<=[.!?])\s+", line):
                s = re.sub(r"\s+", " ", s.replace("\u00a0", " ").replace("\u2019", "'")).strip().lower()
                if re.search(r"[a-z]", s):
                    out.append(s)
    return out


def _repeated_by_page():
    pages = {u: _segments(c.get(u).get_data(as_text=True)) for u in _paths()}
    thr = max(3, int(round(0.3 * len(pages))))
    cnt = collections.Counter(x for s in pages.values() for x in set(s))
    tmpl = {x for x, n in cnt.items() if n >= thr}
    grams = {}
    for u, segs in pages.items():
        w = " ".join(x for x in segs if x not in tmpl).split()
        grams[u] = {tuple(w[i:i + 6]) for i in range(len(w) - 5)}
    where = collections.Counter(g for gs in grams.values() for g in gs)
    return {u: (100 * sum(1 for g in gs if where[g] > 1) / len(gs) if gs else 0) for u, gs in grams.items()}


def test_p2_every_page_at_or_under_15_percent_repeated_text():
    per = _repeated_by_page()
    assert len(per) == 61
    over = sorted((round(v, 1), u) for u, v in per.items() if v > 15)
    assert not over, over
    assert sum(per.values()) / len(per) < 10


def test_p2_tool_page_changes():
    for t in config.TOOLS:
        assert t["r10_figure"].endswith(". Tested on the live site, 26 November 2026."), t["slug"]
        html = c.get(f"/tools/{t['slug']}").get_data(as_text=True)
        assert "The result downloads straight away." in html, t["slug"]
        assert "Up to 50 MB in total per upload</td>" in html, t["slug"]
        d = t.get("device_steps")
        if d:
            assert [l for l, _ in d["devices"]] == [f"{t['name']} on Windows or Mac", f"{t['name']} on iPhone or iPad",
                                                   f"{t['name']} on Android"], t["slug"]
    notes = [config.TOOLS_BY_SLUG[s]["device_steps"]["note"] for s in ("webp-to-jpg", "heic-to-jpg", "png-to-jpg", "jpg-to-png", "pdf-to-png")]
    assert len(set(notes)) == 5


def test_p2_guide_changes():
    for slug, shot in config.R11_GUIDE_SHOTS.items():
        if slug != "convert-word-document-to-pdf-on-iphone":
            assert shot["caption"].endswith(" Screenshot from our test copy of the site, 16 December 2026."), slug
    # The full Zenodo citation stays on the five guides (R10 F10-48) and How we test.
    for slug in ("docx-vs-doc", "pdf-compression-levels-explained", "jpg-vs-png", "powerpoint-to-pdf-and-back"):
        html = c.get(f"/guides/{slug}").get_data(as_text=True)
        assert "Suggested citation: Iqbal, S. (2026). File size and output tests" in html, slug
    home = c.get("/").get_data(as_text=True)
    assert "<caption>Four of our live tests, 26 November 2026</caption>" in home
    assert home.count('<tr><th scope="row"><a href="/tools/') >= 4


def test_p4_in_short_box_on_every_guide_after_the_opening_paragraph():
    for g in config.GUIDES:
        html = c.get(f"/guides/{g['slug']}").get_data(as_text=True)
        main = re.search(r"<main\b.*?</main>", html, re.S).group(0)
        desc = main.index('<p class="tool-page-desc">')
        box = main.index('<aside class="guide-in-short"')
        first_h2 = main.index("<h2")
        assert desc < box < first_h2, g["slug"]
        assert len(g["in_short"]) == 3 and main.count("</li>", box, first_h2) == 3, g["slug"]


def test_p4_questions_block_and_no_faqpage_schema():
    with_faq = 0
    for g in config.GUIDES:
        html = unescape(c.get(f"/guides/{g['slug']}").get_data(as_text=True))
        assert '"FAQPage"' not in html and '"HowTo"' not in html, g["slug"]
        blocks = [s for s in g["sections"] if s.get("faq_block")]
        if g["slug"] in config.P4_NO_FAQ:
            assert not blocks, g["slug"]
            continue
        with_faq += 1
        assert len(blocks) == 1 and blocks[0]["heading"].endswith(": common questions"), g["slug"]
        assert f"<h2>{blocks[0]['heading']}</h2>" in html, g["slug"]
        for sub in blocks[0]["subsections"]:
            assert f"<h3>{sub['heading']}</h3>" in html, (g["slug"], sub["heading"])
    assert with_faq == 30   # Release 11.1, item 5: the photos guide gained its questions


def test_p4_h3_subheadings_in_long_sections():
    for slug, h2, _keep, groups in config.P4_SUBHEADS:
        html = unescape(c.get(f"/guides/{slug}").get_data(as_text=True))
        start = html.index(f"<h2>{h2}</h2>")
        nxt = html.find("<h2", start + 4)
        for h3, _n in groups:
            assert start < html.index(f"<h3>{h3}</h3>") < nxt, (slug, h3)
