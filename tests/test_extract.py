import shutil

import pytest

from fixtures import MED_FACULTY, VET_FACULTY, docx_bytes, rg_ilan_pdf, scanned_pdf_from_png, table_image_png
from vetpato.extract import bytes_to_doc, docx_to_doc, html_to_doc, image_to_doc, pdf_to_doc, sniff
from vetpato.matcher import KESIN, classify
from vetpato.ocr import Ocr

HAS_TESS = shutil.which("tesseract") is not None


def test_pdf_merged_faculty_cell_gives_kesin():
    data = rg_ilan_pdf("Burdur Mehmet Akif Ersoy Üniversitesi", [MED_FACULTY, VET_FACULTY], extra_rows=25)
    doc = pdf_to_doc(data)
    assert doc.pages == 2 and not doc.unreadable
    r = classify(doc.text, doc.rows)
    assert r.level == KESIN
    joined = " ".join(h.snippet for h in r.hits)
    assert "Veteriner" in joined and "Patoloji" in joined
    assert "Dr. Öğretim Üyesi" in r.titles


def test_pdf_without_vet_pathology_is_silent():
    vet_other = ("Veteriner Fakültesi", [VET_FACULTY[1][0], VET_FACULTY[1][2]])
    data = rg_ilan_pdf("Kütahya Sağlık Bilimleri Üniversitesi", [MED_FACULTY, vet_other])
    doc = pdf_to_doc(data)
    assert classify(doc.text, doc.rows).level is None


def test_want_tables_false_skips_tables():
    data = rg_ilan_pdf("Ankara Üniversitesi", [VET_FACULTY])
    doc = pdf_to_doc(data, want_tables=lambda t: False)
    assert doc.rows == [] and "Rektörlüğünden" in doc.text


@pytest.mark.skipif(not HAS_TESS, reason="tesseract yok")
def test_ocr_image_table():
    png = table_image_png([
        "BİRİM | BÖLÜM | ANABİLİM DALI | UNVAN",
        "Veteriner Fakültesi | Klinik Öncesi Bilimler | Patoloji | Arş. Gör. | 1",
        "Tıp Fakültesi | Dahili Tıp Bilimleri | Kardiyoloji | Dr. Öğr. Üyesi | 1",
    ])
    doc = image_to_doc(png, Ocr(auto_install=False))
    assert not doc.unreadable
    assert classify(doc.text, doc.rows).level == KESIN


@pytest.mark.skipif(not HAS_TESS, reason="tesseract yok")
def test_scanned_pdf_uses_ocr():
    png = table_image_png(["VETERİNER FAKÜLTESİ", "Patoloji Anabilim Dalı | Doktor Öğretim Üyesi | 1"])
    pdf = scanned_pdf_from_png(png)
    doc = pdf_to_doc(pdf, ocr=Ocr(auto_install=False))
    assert doc.ocr_images == 1
    assert classify(doc.text, doc.rows).level == KESIN


def test_scanned_pdf_without_ocr_is_unreadable():
    png = table_image_png(["VETERİNER FAKÜLTESİ", "Patoloji Anabilim Dalı"])
    doc = pdf_to_doc(scanned_pdf_from_png(png), ocr=Ocr(enabled=False))
    assert doc.unreadable


def test_html_rowspan_table():
    html = """<html><body><p>Ondokuz Mayıs Üniversitesi Rektörlüğünden:</p>
    <table><tr><th>Birim</th><th>ABD</th><th>Unvan</th></tr>
    <tr><td rowspan="3">Veteriner Fakültesi</td><td>Anatomi</td><td>Arş. Gör.</td></tr>
    <tr><td>Biyokimya</td><td>Arş. Gör.</td></tr>
    <tr><td>Patoloji</td><td>Doçent</td></tr>
    <tr><td>Ziraat Fakültesi</td><td>Fitopatoloji</td><td>Profesör</td></tr></table></body></html>"""
    doc = html_to_doc(html)
    r = classify(doc.text, doc.rows)
    assert r.level == KESIN
    assert any("Veteriner Fakültesi | Patoloji | Doçent" == h.snippet for h in r.hits)
    assert r.titles == ["Doçent"]


def test_html_clean_nav_ignores_menus():
    html = """<html><body><header><div class="logo">Veteriner Fakültesi</div></header>
    <nav><ul><li><a href="/patoloji">Patoloji Anabilim Dalı</a></li><li><a href="/anatomi">Anatomi</a></li></ul></nav>
    <div class="sidebar-menu">Patoloji Anabilim Dalı</div>
    <main><h1>Araştırma Görevlisi Alım İlanı</h1><p>Anatomi Anabilim Dalına araştırma görevlisi alınacaktır.</p></main>
    <footer>Veteriner Fakültesi Dekanlığı</footer></body></html>"""
    doc = html_to_doc(html, clean_nav=True)
    assert "patoloji" not in doc.text.lower()
    assert classify(doc.text, doc.rows, kesin_only=True).level is None


def test_docx_vmerge():
    data = docx_bytes(
        ["Siirt Üniversitesi Rektörlüğünden:", "Öğretim üyesi alınacaktır."],
        [["Birim", "Anabilim Dalı", "Unvan"], ["Veteriner Fakültesi", "Anatomi", "Arş. Gör."], ["", "Patoloji", "Dr. Öğr. Üyesi"]],
    )
    assert sniff(data, "x.docx") == "docx"
    doc = docx_to_doc(data)
    assert classify(doc.text, doc.rows).level == KESIN


def test_bytes_to_doc_dispatch_and_encoding():
    html = "<html><head><meta charset='windows-1254'></head><body>VETERİNER FAKÜLTESİ PATOLOJİ</body></html>".encode("windows-1254")
    doc = bytes_to_doc(html, "https://x/ilan.htm")
    assert "VETERİNER" in doc.text
    assert classify(doc.text, doc.rows).level == KESIN
