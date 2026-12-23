"""Security hotfix (23 Dec 2026): pypdf 6.21.4 -> 7.4.2.

pypdf 6.21.4 has CVE-2026-150312 (GHSA-vxwm-8m4v-3m2w, crafted CMap entries can
use a lot of memory); it is fixed from pypdf 7.2.0. pypdf 7.0.0 also removed
merging content into a page that does not yet belong to a writer
(PageObject.replace_contents raises DeprecationError), which broke the Watermark
PDF tool. These tests run the real PDF tools on generated PDFs.
"""
import os

import pikepdf
import pypdf
from reportlab.pdfgen import canvas

from converters import pdf_tools

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _make_pdf(path, pages=3):
    c = canvas.Canvas(str(path), pagesize=(595, 842))
    for i in range(pages):
        c.setFont("Helvetica", 16)
        c.drawString(72, 760, f"Hotfix page {i + 1}")
        c.showPage()
    c.save()


def _page_content(page):
    """The text shown on a page (Tj, ', \" and TJ strings), as bytes."""
    shown = []
    for operands, op in pikepdf.parse_content_stream(page):
        if str(op) in ("Tj", "'", '"'):
            shown.append(bytes(operands[-1]))
        elif str(op) == "TJ":
            shown.extend(bytes(x) for x in operands[0] if isinstance(x, pikepdf.String))
    return b" ".join(shown)


def test_requirements_pin_pypdf_7_4_2():
    for name in ("requirements.txt", "requirements-lock.txt"):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip().lower().startswith("pypdf==")]
        assert lines == ["pypdf==7.4.2"], (name, lines)


def test_installed_pypdf_has_the_cve_fix():
    major, minor = (int(x) for x in pypdf.__version__.split(".")[:2])
    assert (major, minor) >= (7, 2)


def test_watermark_stamps_every_page_and_keeps_the_text(tmp_path):
    src, out = tmp_path / "in.pdf", tmp_path / "out.pdf"
    _make_pdf(src)
    pdf_tools.watermark_pdf(str(src), str(out), "HOTFIX MARK")
    with pikepdf.open(out) as pdf:
        assert len(pdf.pages) == 3
        for i, page in enumerate(pdf.pages):
            data = _page_content(page)
            assert b"HOTFIX MARK" in data
            assert f"Hotfix page {i + 1}".encode() in data


def test_watermark_keeps_owner_restrictions(tmp_path):
    src, restricted, out = tmp_path / "in.pdf", tmp_path / "restricted.pdf", tmp_path / "out.pdf"
    _make_pdf(src, pages=2)
    with pikepdf.open(src) as pdf:
        pdf.save(restricted, encryption=pikepdf.Encryption(
            user="", owner="owner-pass", R=6, allow=pikepdf.Permissions(extract=False)))
    pdf_tools.watermark_pdf(str(restricted), str(out), "HOTFIX MARK")
    with pikepdf.open(out) as pdf:
        assert pdf.is_encrypted and not pdf.allow.extract
        assert all(b"HOTFIX MARK" in _page_content(p) for p in pdf.pages)


def test_merge_split_rotate_still_work(tmp_path):
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    _make_pdf(a, pages=2)
    _make_pdf(b, pages=3)
    merged = tmp_path / "merged.pdf"
    pdf_tools.merge_pdfs([str(a), str(b)], str(merged))
    with pikepdf.open(merged) as pdf:
        assert len(pdf.pages) == 5
    parts_dir = tmp_path / "split"
    parts_dir.mkdir()
    parts = pdf_tools.split_pdf(str(b), str(parts_dir))
    assert len(parts) == 3
    for p in parts:
        with pikepdf.open(p) as pdf:
            assert len(pdf.pages) == 1
    rotated = tmp_path / "rotated.pdf"
    pdf_tools.rotate_pdf(str(a), str(rotated), 90)
    with pikepdf.open(rotated) as pdf:
        assert [int(p.obj.get("/Rotate", 0)) for p in pdf.pages] == [90, 90]
