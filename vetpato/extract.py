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

def pdf_to_doc(data: bytes, ocr=None, want_tables: Callable[[str], bool] | None = None, max_pages: int = 120) -> Doc:
    """PDF'ten metin ve tablo satırları.

    Metin hızlı çıkarılır (pdfium). Yavaş tablo çıkarımı (pdfplumber) yalnızca
    "patoloji" geçen sayfalarda ve bir önceki sayfada yapılır; çünkü eşleşme
    ancak bu satırlarda olabilir. Metni olmayan (taranmış) sayfalar OCR ile okunur.
    want_tables(katlanmış_tam_metin) False dönerse tablo çıkarımı hiç yapılmaz.
    """
    from .matcher import pato_spans  # döngüsel içe aktarmayı önlemek için burada

    texts: list[str] = []
    ocr_images = 0
    scanned = 0
    pages = 0
    to_ocr: list[tuple[int, object]] = []
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(data)
        try:
            pages = len(pdf)
            use_ocr = None  # OCR gerekirse ilk taranmış sayfada denetlenir (gereksiz kurulum olmasın)
            for i in range(min(pages, max_pages)):
                page = pdf[i]
                try:
                    tp = page.get_textpage()
                    t = tp.get_text_range() or ""
                    tp.close()
                    if len(t.strip()) < 120 and _big_image(page, pdfium):  # taranmış sayfa / resimli tablo
                        scanned += 1
                        if use_ocr is None:
                            use_ocr = ocr is not None and ocr.available()
                        if use_ocr:
                            try:
                                to_ocr.append((i, page.render(scale=220 / 72).to_pil()))
                            except Exception as e:  # noqa: BLE001
                                log.warning("PDF sayfası görüntüye çevrilemedi: %s", e)
                finally:
                    page.close()
                texts.append(t.replace("\r\n", "\n").replace("\r", "\n"))
        finally:
            pdf.close()
        if to_ocr:
            for (i, _img), txt in zip(to_ocr, ocr.many([img for _i, img in to_ocr])):
                if txt.strip():
                    texts[i] = (texts[i] + "\n" + txt).strip()
                    ocr_images += 1
    except Exception as e:  # noqa: BLE001
        log.warning("pdfium okuyamadı (%s); pdfplumber deneniyor.", e)
        texts = _pdfplumber_text(data, max_pages)
        pages = pages or len(texts)

    text = "\n".join(texts)
    rows: list[list[str]] = []
    if texts and (want_tables is None or want_tables(fold(text))):
        sel: set[int] = set()
        for i, t in enumerate(texts):
            if pato_spans(fold(t)):
                sel.update({i - 1, i} if i > 0 else {i})
        if sel:
            rows = _pdf_tables(data, sorted(sel))
    unreadable = len(re.sub(r"\s+", "", text)) < 40 or (scanned and not ocr_images and scanned >= max(1, pages // 2))
    return Doc(text=text, rows=rows, kind="pdf", pages=pages, ocr_images=ocr_images, unreadable=bool(unreadable))


def _big_image(page, pdfium) -> bool:
    """Sayfanın en az dörtte birini kaplayan bir resim var mı (logo/imza değil, taranmış içerik)?"""
    try:
        w, h = page.get_size()
        area = max(1.0, w * h)
        for obj in page.get_objects(filter=(pdfium.raw.FPDF_PAGEOBJ_IMAGE,)):
            left, bottom, right, top = obj.get_bounds()
            if (right - left) * (top - bottom) / area >= 0.25:
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _pdfplumber_text(data: bytes, max_pages: int) -> list[str]:
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return [(p.extract_text() or "") for p in pdf.pages[:max_pages]]
    except Exception as e:  # noqa: BLE001
        log.warning("PDF metni çıkarılamadı: %s", e)
        return []


def _pdf_tables(data: bytes, page_indices: list[int]) -> list[list[str]]:
    """Seçili sayfalardaki tablolar; dikey birleşik hücreler üstteki değerle doldurulur."""
    try:
        import pdfplumber
    except ImportError:  # pragma: no cover
        return []
    rows: list[list[str]] = []
    prev: list[str] | None = None
    prev_cols = -1
    last_idx = None
    try:
        with pdfplumber.open(io.BytesIO(data), pages=[i + 1 for i in page_indices]) as pdf:
            for idx, page in zip(page_indices, pdf.pages):
                if last_idx is not None and idx != last_idx + 1:
                    rows.append([])
                    prev, prev_cols = None, -1
                last_idx = idx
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
    except Exception as e:  # noqa: BLE001
        log.warning("PDF tabloları çıkarılamadı: %s", e)
    return rows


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
