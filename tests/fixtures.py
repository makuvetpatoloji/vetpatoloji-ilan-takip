"""Testler için Resmî Gazete benzeri PDF, resim ve HTML üreticileri."""

from __future__ import annotations

import io

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

MUAFIYET = (
    "MUAFİYET: Tıpta, diş hekimliğinde, veteriner hekimlikte ve eczacılıkta uzmanlık eğitimini "
    "tamamlamış olanlar ile doktora/sanatta yeterlik eğitimini tamamlamış olanlardan ALES şartı aranmaz."
)


def _styles():
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    try:
        pdfmetrics.getFont("DejaVu")
    except KeyError:
        pdfmetrics.registerFont(TTFont("DejaVu", FONT))
    return ParagraphStyle("n", fontName="DejaVu", fontSize=8, leading=10), ParagraphStyle(
        "h", fontName="DejaVu", fontSize=11, leading=14
    )


def rg_ilan_pdf(university: str, faculties: list[tuple[str, list[tuple[str, str, str, str]]]], extra_rows: int = 0) -> bytes:
    """faculties: [(fakülte, [(bölüm, anabilim dalı, unvan, açıklama), ...]), ...]

    Fakülte hücresi, o fakültenin bütün satırlarını kapsayan BİRLEŞİK hücredir
    (RG ilanlarındaki gibi). extra_rows ile tablo ikinci sayfaya taşırılabilir.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    st, h = _styles()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=30, rightMargin=30)
    story = [
        Paragraph(f"{university} Rektörlüğünden:", h),
        Paragraph("ÖĞRETİM ÜYESİ VE ÖĞRETİM ELEMANI ALIM İLANI", h),
        Paragraph(
            "Üniversitemiz birimlerine 2547 sayılı Yükseköğretim Kanunu ve ilgili yönetmelikler uyarınca "
            "aşağıda belirtilen kadrolara öğretim elemanı alınacaktır. Başvurular ilanın Resmî Gazete'de "
            "yayımlandığı tarihten itibaren 15 (onbeş) gün içinde yapılacaktır.",
            st,
        ),
        Paragraph(MUAFIYET, st),
        Spacer(1, 8),
    ]
    data = [[Paragraph(x, st) for x in ["BİRİM", "BÖLÜM", "ANABİLİM DALI", "KADRO UNVANI", "DERECE", "ADET", "AÇIKLAMA"]]]
    spans = []
    for fak, rows in faculties:
        start = len(data)
        for i, (bolum, abd, unvan, acik) in enumerate(rows):
            data.append([Paragraph(fak if i == 0 else "", st), Paragraph(bolum, st), Paragraph(abd, st),
                         Paragraph(unvan, st), "1", "1", Paragraph(acik, st)])
        if len(rows) > 1:
            spans.append(("SPAN", (0, start), (0, start + len(rows) - 1)))
    for i in range(extra_rows):
        data.append([Paragraph("Mühendislik Fakültesi", st), Paragraph("Makine", st), Paragraph(f"Konstrüksiyon {i}", st),
                     Paragraph("Arş. Gör.", st), "5", "1", Paragraph("Makine mühendisliği lisans mezunu olmak.", st)])
    t = Table(data, colWidths=[70, 70, 80, 60, 35, 30, 190], repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")] + spans))
    story.append(t)
    doc.build(story)
    return buf.getvalue()


VET_FACULTY = (
    "Veteriner Fakültesi",
    [
        ("Temel Bilimler", "Anatomi", "Arş. Gör.", "Anatomi alanında yüksek lisans yapıyor olmak."),
        ("Klinik Öncesi Bilimler", "Patoloji", "Dr. Öğr. Üyesi", "İlgili alanda doktora yapmış olmak. Histopatoloji ve immünohistokimya alanında çalışmaları olmak."),
        ("Klinik Bilimler", "Cerrahi", "Öğr. Gör.", "Cerrahi alanında doktora yapmış olmak."),
        ("Temel Bilimler", "Fizyoloji", "Arş. Gör.", "Fizyoloji alanında yüksek lisans yapıyor olmak."),
    ],
)
MED_FACULTY = (
    "Tıp Fakültesi",
    [
        ("Temel Tıp Bilimleri", "Tıbbi Patoloji", "Doçent", "Tıbbi Patoloji uzmanı olmak."),
        ("Dahili Tıp Bilimleri", "Kardiyoloji", "Dr. Öğr. Üyesi", "Kardiyoloji uzmanı olmak."),
    ],
)


def table_image_png(lines: list[str]) -> bytes:
    """Basit, taranmış ilan tablosu benzeri bir resim (OCR testi için)."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(FONT, 28)
    w, h = 1700, 80 + 60 * len(lines)
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    y = 40
    for line in lines:
        d.rectangle([20, y - 8, w - 20, y + 48], outline="black", width=2)
        d.text((35, y), line, fill="black", font=font)
        y += 60
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def scanned_pdf_from_png(png: bytes) -> bytes:
    """Metin katmanı olmayan (taranmış) PDF."""
    from PIL import Image

    img = Image.open(io.BytesIO(png)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PDF", resolution=150)
    return buf.getvalue()


def docx_bytes(paragraphs: list[str], table: list[list[str]], vmerge_first_col: bool = True) -> bytes:
    """Asgari geçerli DOCX (dikey birleşik ilk sütun ile)."""
    import zipfile

    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    body = "".join(f"<w:p><w:r><w:t>{esc(p)}</w:t></w:r></w:p>" for p in paragraphs)
    trs = []
    for ri, row in enumerate(table):
        tcs = []
        for ci, cell in enumerate(row):
            pr = ""
            if ci == 0 and vmerge_first_col and ri > 0:
                pr = "<w:tcPr><w:vMerge/></w:tcPr>" if ri > 1 else '<w:tcPr><w:vMerge w:val="restart"/></w:tcPr>'
            tcs.append(f"<w:tc>{pr}<w:p><w:r><w:t>{esc(cell)}</w:t></w:r></w:p></w:tc>")
        trs.append("<w:tr>" + "".join(tcs) + "</w:tr>")
    body += "<w:tbl>" + "".join(trs) + "</w:tbl>"
    doc_xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document {W}><w:body>{body}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml", doc_xml)
    return buf.getvalue()
