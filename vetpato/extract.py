"""Belgeleri (PDF, HTML, DOCX, resim) metin + tablo satırlarına çevirir."""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

from .text import fold

log = logging.getLogger(__name__)


@dataclass
class Doc:
    text: str
    rows: list[list[str]] = field(default_factory=list)
    kind: str = "text"
    pages: int = 0
    ocr_images: int = 0
    unreadable: bool = False  # içerik okunamadı (taranmış belge, OCR yok vb.)
    skipped: str | None = None  # kapsam dışı (akademik değil) vb.
    published: str | None = None  # ISO tarih (biliniyorsa)
    note: str = ""


# ---------------------------------------------------------------------------
# Tür tespiti ve kod çözme
# ---------------------------------------------------------------------------

def sniff(data: bytes, url: str = "") -> str:
    head = data[:8]
    if head.startswith(b"%PDF") or b"%PDF-" in data[:1024]:
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
            if "word/document.xml" in names:
                return "docx"
        except zipfile.BadZipFile:
            pass
        return "zip"
    if head.startswith(b"\x89PNG") or head[:3] == b"\xff\xd8\xff" or head[:4] == b"GIF8" or (head[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return "image"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"  # eski .doc/.xls: desteklenmiyor
    return "html"


def decode_html(data: bytes, content_type: str = "") -> str:
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    cands = [m.group(1)] if m else []
    mm = re.search(rb"charset\s*=\s*[\"']?([\w-]+)", data[:6000], re.I)
    if mm:
        cands.append(mm.group(1).decode("ascii", "ignore"))
    cands += ["utf-8", "windows-1254"]
    for enc in cands:
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("windows-1254", errors="replace")


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def pdf_to_doc(data: bytes, ocr=None, want_tables: Callable[[str], bool] | None = None, max_pages: int = 80) -> Doc:
    """PDF'ten metin ve tablo satırları.

    want_tables(katlanmış_metin) False dönerse pahalı tablo çıkarımı atlanır.
    Metni olmayan (taranmış) sayfalar, OCR varsa okunur.
    """
    try:
        import pdfplumber
    except ImportError:  # pragma: no cover
        pdfplumber = None

    texts: list[str] = []
    rows: list[list[str]] = []
    ocr_images = 0
    pages = 0
    scanned_pages = 0
    if pdfplumber is not None:
        try:
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                pages = len(pdf.pages)
                plist = pdf.pages[:max_pages]
                for page in plist:
                    try:
                        t = page.extract_text() or ""
                    except Exception:  # noqa: BLE001
                        t = ""
                    if len(t.strip()) < 120 and page.images:
                        scanned_pages += 1
                        if ocr is not None and ocr.available():
                            try:
                                img = page.to_image(resolution=250).original
                                t = (t + "\n" + ocr.image_to_text(img)).strip()
                                ocr_images += 1
                            except Exception as e:  # noqa: BLE001
                                log.warning("PDF sayfası OCR yapılamadı: %s", e)
                    texts.append(t)
                full = "\n".join(texts)
                if want_tables is None or want_tables(fold(full)):
                    rows = _pdf_tables(plist)
        except Exception as e:  # noqa: BLE001
            log.warning("pdfplumber okuyamadı (%s); yedek yönteme geçiliyor.", e)
            texts, rows = [], []
    if not texts:
        texts = [_pdfium_text(data)]
    text = "\n".join(texts)
    unreadable = len(re.sub(r"\s+", "", text)) < 40 or (scanned_pages and not ocr_images and scanned_pages >= max(1, pages // 2))
    return Doc(text=text, rows=rows, kind="pdf", pages=pages, ocr_images=ocr_images, unreadable=bool(unreadable))


def _pdf_tables(pages) -> list[list[str]]:
    rows: list[list[str]] = []
    prev: list[str] | None = None
    prev_cols = -1
    for page in pages:
        try:
            tables = page.extract_tables()
        except Exception:  # noqa: BLE001
            continue
        for tb in tables:
            if not tb:
                continue
            cols = max(len(r) for r in tb)
            if cols != prev_cols:
                rows.append([])  # yeni tablo: bölüm başlığı bağlamını sıfırla
                prev = None
            prev_cols = cols
            for r in tb:
                cells = list(r) + [None] * (cols - len(r))
                if prev is not None:
                    # Birleşik (dikey) hücreler pdfplumber'da None gelir: üstteki değerle doldur
                    cells = [prev[i] if c is None else c for i, c in enumerate(cells)]
                cells = ["" if c is None else str(c) for c in cells]
                rows.append(cells)
                prev = cells
    return rows


def _pdfium_text(data: bytes) -> str:
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(data)
        out = []
        for i in range(min(len(pdf), 80)):
            tp = pdf[i].get_textpage()
            out.append(tp.get_text_range())
        return "\n".join(out)
    except Exception as e:  # noqa: BLE001
        log.warning("PDF metni çıkarılamadı: %s", e)
        return ""


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_NAVLIKE = re.compile(
    r"(?:^|[\s_\-])(?:nav|navbar|navigation|menu|mega-?menu|header|footer|sidebar|side-?bar|breadcrumb|"
    r"dropdown|cookie|social|share|related|popular|widget|slider|carousel)(?:$|[\s_\-])",
    re.I,
)


def html_to_doc(html: str, clean_nav: bool = False) -> Doc:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "noscript", "template", "svg", "iframe"]):
        t.decompose()
    if clean_nav:
        for t in soup(["nav", "header", "footer", "aside", "form", "button", "select"]):
            t.decompose()
        for t in list(soup.find_all(True)):
            if getattr(t, "decomposed", False):
                continue
            try:
                attrs = " ".join(t.get("class") or []) + " " + (t.get("id") or "")
            except Exception:  # noqa: BLE001
                continue
            if attrs.strip() and _NAVLIKE.search(attrs):
                t.decompose()
        for a in list(soup.find_all("a")):
            a.decompose()  # menü ve kenar listelerindeki bağlantı metinleri
    rows: list[list[str]] = []
    for table in soup.find_all("table"):
        grid = expand_table(table)
        if grid:
            rows.append([])
            rows.extend(grid)
    text = soup.get_text("\n")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return Doc(text=text, rows=rows, kind="html")


def expand_table(table) -> list[list[str]]:
    """rowspan/colspan'ları açarak tabloyu düz ızgaraya çevirir."""
    trs = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
    grid: list[list[str]] = []
    pending: dict[int, tuple[int, str]] = {}
    for tr in trs:
        cells = tr.find_all(["td", "th"], recursive=False)
        row: list[str] = []
        col = 0
        ci = 0
        while ci < len(cells) or col in pending:
            if col in pending:
                left, txt = pending[col]
                row.append(txt)
                if left <= 1:
                    del pending[col]
                else:
                    pending[col] = (left - 1, txt)
                col += 1
                continue
            cell = cells[ci]
            ci += 1
            txt = cell.get_text(" ", strip=True)
            rs = _int_attr(cell, "rowspan")
            cs = _int_attr(cell, "colspan")
            for _ in range(cs):
                row.append(txt)
                if rs > 1:
                    pending[col] = (rs - 1, txt)
                col += 1
        if any(c.strip() for c in row):
            grid.append(row)
    return grid


def _int_attr(cell, name: str) -> int:
    try:
        return max(1, min(100, int(str(cell.get(name, 1)).strip() or 1)))
    except ValueError:
        return 1


def html_links(html: str, base_url: str) -> list[tuple[str, str]]:
    """Sayfadaki (mutlak_url, bağlantı_metni) çiftleri."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = urljoin(base_url, href).split("#")[0]
        text = a.get_text(" ", strip=True) or a.get("title") or ""
        if url in seen:
            continue
        seen.add(url)
        out.append((url, text))
    return out


# ---------------------------------------------------------------------------
# DOCX ve resim
# ---------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_to_doc(data: bytes) -> Doc:
    z = zipfile.ZipFile(io.BytesIO(data))
    root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(_W + "body")
    texts: list[str] = []
    rows: list[list[str]] = []

    def ptext(p) -> str:
        return "".join(t.text or "" for t in p.iter(_W + "t"))

    for el in list(body) if body is not None else []:
        if el.tag == _W + "p":
            texts.append(ptext(el))
        elif el.tag == _W + "tbl":
            rows.append([])
            prev: list[str] | None = None
            for tr in el.iter(_W + "tr"):
                cells: list[str] = []
                for tc in tr.findall(_W + "tc"):
                    pr = tc.find(_W + "tcPr")
                    span = 1
                    vmerge = None
                    if pr is not None:
                        gs = pr.find(_W + "gridSpan")
                        if gs is not None:
                            try:
                                span = max(1, int(gs.get(_W + "val", "1")))
                            except ValueError:
                                span = 1
                        vmerge = pr.find(_W + "vMerge")
                    txt = "\n".join(ptext(p) for p in tc.iter(_W + "p")).strip()
                    if vmerge is not None and vmerge.get(_W + "val") in (None, "continue") and prev and len(cells) < len(prev):
                        txt = prev[len(cells)]
                    cells.extend([txt] * span)
                rows.append(cells)
                prev = cells
                texts.append(" | ".join(cells))
    return Doc(text="\n".join(texts), rows=rows, kind="docx")


def image_to_doc(data: bytes, ocr) -> Doc:
    if ocr is None or not ocr.available():
        return Doc(text="", kind="image", unreadable=True, note="OCR yok")
    try:
        txt = ocr.image_to_text(data)
    except Exception as e:  # noqa: BLE001
        log.warning("Resim OCR yapılamadı: %s", e)
        return Doc(text="", kind="image", unreadable=True, note=str(e))
    return Doc(text=txt, kind="image", ocr_images=1, unreadable=len(txt.strip()) < 20)


def bytes_to_doc(data: bytes, url: str, ocr=None, *, content_type: str = "", clean_nav: bool = False,
                 want_tables: Callable[[str], bool] | None = None) -> Doc:
    kind = sniff(data, url)
    if kind == "pdf":
        return pdf_to_doc(data, ocr=ocr, want_tables=want_tables)
    if kind == "docx":
        return docx_to_doc(data)
    if kind == "image":
        return image_to_doc(data, ocr)
    if kind in ("zip", "ole"):
        return Doc(text="", kind=kind, unreadable=True, note="desteklenmeyen dosya türü")
    return html_to_doc(decode_html(data, content_type), clean_nav=clean_nav)


def merge_docs(docs: list[Doc], kind: str = "birlesik") -> Doc:
    out = Doc(text="", kind=kind)
    texts = []
    for d in docs:
        texts.append(d.text)
        if d.rows:
            out.rows.append([])
            out.rows.extend(d.rows)
        out.ocr_images += d.ocr_images
        out.pages += d.pages
    out.text = "\n".join(texts)
    out.unreadable = all(d.unreadable for d in docs) if docs else True
    return out
