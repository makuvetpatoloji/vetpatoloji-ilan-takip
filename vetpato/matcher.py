"""Veteriner + Patoloji eşleştirme motoru.

Seviyeler
---------
KESİN : Aynı tablo satırında (birleşik hücreler ve bölüm başlıkları dahil) ya da
        metinde en fazla ±3 satır içinde hem "veteriner" hem "patoloji" geçiyor.
MYO   : Meslek yüksekokulunda patoloji kadrosu; "veteriner" yazmıyor ama tıbbi de
        değil (ör. "Patoloji alanında doktora yapmış olmak"). Veteriner patoloğun
        başvurabileceği kadrolar kaçmasın diye ayrı etiketle bildirilir.
OLASI : Aynı belgede ikisi de geçiyor ama yan yana değil. "Kaçırmamak" için bu
        da bildirilir, mesajda "kontrol et" diye işaretlenir.

Yanlış alarmı azaltan kurallar
------------------------------
* "Tıbbi patoloji", "fitopatoloji", "bitki/oral/dil-konuşma patolojisi" gibi
  veteriner dışı alanlar patoloji sayılmaz.
* İlanların çoğunda geçen muafiyet cümlesi ("tıpta, diş hekimliğinde,
  veteriner hekimlikte ve eczacılıkta uzmanlık...") veteriner bağlamı sayılmaz.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .text import Joined, collapse, fold_line, fuzzy_spans, split_lines

KESIN = "kesin"
MYO = "myo"  # MYO'da patoloji kadrosu, veteriner şartı yazmıyor (tıbbi değil)
OLASI = "olasi"
SEVIYE_SIRASI = {KESIN: 3, MYO: 2, OLASI: 1}

PATO_RE = re.compile(r"p\s*a\s*t\s*h?\s*o\s*l\s*o\s*[jg]")
VET_RE = re.compile(
    r"v\s*e\s*t\s*e\s*r\s*i\s*n\s*(?:e\s*r|a\s*r\s*y)"  # veteriner, veterinerlik, veterinary
    r"|\bvet\s*[.\-/]\s*(?:fak|hek|hk|sag|bil|pat)"  # Vet. Fak. / Vet.Hek. / Vet. Sağ.
    r"|\bvet\s+(?:fak|hek|sag)"
)
# "patoloji"den hemen önce gelirse veteriner dışı alan sayılan sözcükler
EXCL_BEFORE = re.compile(
    r"(?:\b(?:tibbi|bitki|bitkisel|oral|cene|maksillofasiyal|konusma|dil|orman|insan)[\s,\-]+|fito[\s\-]*)$"
)
MEDICAL_LINE = re.compile(r"\btip\s*fak|\btibbi\b|dis\s*hekimligi\s*fak|eczacilik\s*fak|\btip\s*doktor")
MYO_CTX = re.compile(r"meslek\s*yuksek\s*okul|\bm\.?\s?y\.?\s?o\b|laboratuvar\s*teknik|\blaborant")
# MYO program adı ("Patoloji Laboratuvar Teknikleri") tek başına patoloji kadrosu sayılmaz
PROGRAM_NAME = re.compile(r"patoloji\s*lab\w*\.?\s*(?:tek\w*\.?)?(?:\s*(?:pr\.|program\w*))?")
# Veteriner dışı lisans şartı (biyoloji mezunu vb.) olan MYO kadroları veteriner patoloğa uygun değildir
NONVET_DEGREE = re.compile(
    r"(?:biyoloji|biyolog|kimya|hemsirelik|ebelik|eczacilik|biyoteknoloji|tibbi\s*laboratuvar)[^.;|]{0,40}?"
    r"(?:lisans|mezun|tamamla)|lisans\w*[^.;|]{0,40}?(?:biyoloji|kimya|hemsirelik|eczacilik|biyoteknoloji)"
)
MEDICAL_REQ = re.compile(
    r"tip\s*fakultesi\s*(?:lisans\s*)?mezun|tipta\s*uzman|tibbi\s*patoloji\s*(?:uzman|alaninda)|"
    r"uzman\s*hekim|hekim\s*olmak|tip\s*doktoru|\btip\s*fak"
)

# Muafiyet kalıpları (veteriner bağlamı sayılmaz)
LOCATIVE_RE = re.compile(r"veteriner\s*hekimli(?:kte|ginde)")
LIST_FORM_RE = re.compile(
    r"(?:\btip(?:ta)?\b|dis\s*hekimli\w*|eczacil\w*)[\s,]+[a-z\s,]{0,60}?"
    r"(veteriner\w*(?:\s+(?:hekimli\w*|fakulte\w*))?)"
    r"(?=[^.;]{0,200}?(?:uzman|\bales\b|muaf|aranmaz|sayil|yabanci\s*dil|\byds\b|yokdil))"
)

ACADEMIC_RE = re.compile(
    r"universite|rektorlu|enstitusu|yuksekokul|ogretim\s*uyes|ogretim\s*elema|"
    r"ogretim\s*gorevli|arastirma\s*gorevli|akademik\s*personel"
)


@dataclass
class Hit:
    level: str
    snippet: str
    titles: list[str] = field(default_factory=list)
    unit: str = ""
    strong: bool = True  # "patoloji" kendi başına geçiyor (yalnızca "histopatolojik" değil)


@dataclass
class Result:
    level: str | None = None
    hits: list[Hit] = field(default_factory=list)
    vet_in_doc: bool = False
    pato_in_doc: bool = False

    @property
    def matched(self) -> bool:
        return self.level is not None

    def _main_hits(self) -> list[Hit]:
        strong = [h for h in self.hits if h.strong]
        return strong or self.hits

    @property
    def unit(self) -> str:
        return next((h.unit for h in self._main_hits() if h.unit), "")

    @property
    def titles(self) -> list[str]:
        out: list[str] = []
        for h in self._main_hits():
            for t in h.titles:
                if t not in out:
                    out.append(t)
        return out


# ---------------------------------------------------------------------------
# Temel algılayıcılar (katlanmış metin alır)
# ---------------------------------------------------------------------------

def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def pato_spans(text: str) -> list[tuple[int, int]]:
    """Veteriner dışı alanlar (tıbbi, fito...) hariç patoloji geçen yerler."""
    spans = [(m.start(), m.end()) for m in PATO_RE.finditer(text)]
    spans += fuzzy_spans(text, "pato")
    keep = []
    for s, e in _merge(spans):
        if EXCL_BEFORE.search(text[max(0, s - 32) : s]):
            continue
        keep.append((s, e))
    return keep


_HISTO_BEFORE = re.compile(r"histo[\s-]*$")


def strong_pato(folded: str) -> bool:
    """Patoloji kendi başına geçiyor mu? ("histopatolojik değerlendirme" gibi geçişler zayıf sayılır.)"""
    return any(not _HISTO_BEFORE.search(folded[max(0, s - 8) : s]) for s, _e in pato_spans(folded))


def vet_spans(text: str) -> list[tuple[int, int]]:
    spans = [(m.start(), m.end()) for m in VET_RE.finditer(text)]
    spans += fuzzy_spans(text, "vet")
    return _merge(spans)


def has_vet(text: str) -> bool:
    return bool(VET_RE.search(text)) or bool(fuzzy_spans(text, "vet"))


def strip_boilerplate(text: str) -> str:
    """Muafiyet kalıplarındaki 'veteriner' sözcüklerini boşlukla değiştirir (uzunluk korunur)."""
    chars = list(text)

    def blank(s: int, e: int) -> None:
        for k in range(s, e):
            if chars[k] != "\n":
                chars[k] = " "

    for m in LOCATIVE_RE.finditer(text):
        if not PATO_RE.search(text[max(0, m.start() - 100) : m.end() + 100]):
            blank(m.start(), m.end())
    for m in LIST_FORM_RE.finditer(text):
        if not PATO_RE.search(text[m.start() : m.end() + 200]):
            blank(m.start(1), m.end(1))
    return "".join(chars)


def looks_academic(folded_text: str) -> bool:
    return bool(ACADEMIC_RE.search(folded_text))


# ---------------------------------------------------------------------------
# Kadro unvanı, son başvuru, kurum adı
# ---------------------------------------------------------------------------

PROF, DOC, DR, OGRGOR, ARSGOR = "Profesör", "Doçent", "Dr. Öğretim Üyesi", "Öğretim Görevlisi", "Araştırma Görevlisi"
OGRETIM_UYESI = (PROF, DOC, DR)
OGRETIM_ELEMANI = (OGRGOR, ARSGOR)

_TITLE_RULES = [
    (PROF, re.compile(r"\bprof(?:esor|\b|\.)")),
    # "Doçent unvanı almış olmak" bir şarttır, kadro değil
    (DOC, re.compile(r"\bdoc(?:ent\b(?!\s*(?:unvan|kadrosundaki))|\.(?!\s*unvan)|\s+dr)")),
    (DR, re.compile(r"\b(?:dr|doktor)\.?\s*og(?:r|retim)\.?\s*u|\bogr\.?\s*uy")),
    (OGRGOR, re.compile(r"\bogr\.?\s*gor|\bogretim\s*gorevli")),
    (ARSGOR, re.compile(r"\bar(?:a?s)?\.?\s*gor|\barastirma\s*gorevli")),
]
# OCR'da sütunlar karıştığında "Dr. Öğr. ... Üyesi" ayrık okunabilir (yalnızca başka unvan yoksa)
_LOOSE_DR = re.compile(r"\bogr\.?\s[^|]{0,60}?\buyesi\b")


def kadro_titles(folded: str) -> list[str]:
    found = [name for name, rx in _TITLE_RULES if rx.search(folded)]
    if not found and _LOOSE_DR.search(folded):
        found = [DR]
    return found


def titles_from_cells(cells: list[str]) -> list[str]:
    """Tablo satırında önce kısa hücrelere bakılır (unvan sütunu); uzun açıklama hücresindeki
    "Doçent unvanı almış olmak" gibi şartlar kadro sanılmasın."""
    short = [fold_line(c) for c in cells if c and len(c) <= 45]
    found: list[str] = []
    for c in short:
        for t in kadro_titles(c):
            if t not in found:
                found.append(t)
    return found or kadro_titles(fold_line(" | ".join(cells)))


_UNIT_CELL = re.compile(r"fakultesi|yuksekokul|\bmyo\b|enstitusu|konservatuvar")
_UNIT_TEXT = re.compile(
    r"((?:[0-9A-Za-zÇĞİÖŞÜçğıöşüÂâÎîÛû.'’\-]+\s+){0,5}?"
    r"(?:Fakültesi|FAKÜLTESİ|Meslek\s+Yüksekokulu|MESLEK\s+YÜKSEKOKULU|Yüksekokulu|YÜKSEKOKULU|MYO))"
)


def tr_title(s: str) -> str:
    """'VETERİNER FAKÜLTESİ' → 'Veteriner Fakültesi' (tamamı büyük harfse)."""
    if s != s.upper():
        return s
    words = []
    for w in s.split():
        low = w.replace("I", "ı").replace("İ", "i").lower()
        words.append(low[:1].replace("i", "İ").upper() + low[1:] if low[:1] in "iı" else low[:1].upper() + low[1:])
    return " ".join(words)


def unit_from_cells(cells: list[str], section: str = "") -> str:
    fac = next((c for c in cells if len(c) <= 90 and _UNIT_CELL.search(fold_line(c))), "")
    if not fac and section and _UNIT_CELL.search(fold_line(section)):
        fac = section
    abd = next((c for c in cells if len(c) <= 70 and pato_spans(fold_line(c))), "")
    parts = [tr_title(collapse(x)) for x in (fac, abd) if x]
    return " — ".join(dict.fromkeys(parts))


def unit_from_text(raw: str) -> str:
    m = _UNIT_TEXT.search(collapse(raw))
    return tr_title(m.group(1).strip()) if m else ""


_DATE = r"(\d{1,2})[./](\d{1,2})[./](\d{4})"


def _mkdate(d: str, m: str, y: str) -> date | None:
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def estimate_deadline(folded: str, published: date | None) -> tuple[date | None, bool]:
    """(son başvuru tarihi, tahmini mi?)"""
    text = re.sub(r"\s+", " ", folded)
    floor = published or date(2000, 1, 1)
    for m in re.finditer(r"son\s*basvuru|basvuru\s*(?:tarihleri|suresi|bitis)|ilan\s*(?:tarihi|suresi)", text):
        win = text[m.start() : m.start() + 220]
        rng = re.search(_DATE + r"\s*[-–]\s*" + _DATE, win)
        if rng:
            end = _mkdate(*rng.groups()[3:6])
            if end and end >= floor:
                return end, False
        ds = [_mkdate(*g) for g in re.findall(_DATE, win)]
        ds = [d for d in ds if d and d >= floor]
        if ds:
            return max(ds), False
    if published:
        rel = re.search(r"(?:yayim|yayin)\w*[^.]{0,80}?itibaren\s*(\d{1,2})\s*(?:\([a-z\s]+\)\s*)?(is\s*gunu|gun)", text)
        if rel:
            n = int(rel.group(1))
            if "is" in rel.group(2):
                d, left = published, n
                while left > 0:
                    d += timedelta(days=1)
                    if d.weekday() < 5:
                        left -= 1
                return d, False
            return published + timedelta(days=n - 1), False
        return published + timedelta(days=14), True
    return None, True


_INST_LINE = re.compile(r"universitesi|enstitusu|rektorlu")


def institution_name(raw_text: str) -> str | None:
    """Belgenin ilk satırlarından kurum adını bulur (ör. '... Üniversitesi Rektörlüğünden')."""
    for line in split_lines(raw_text)[:25]:
        f = fold_line(line)
        if _INST_LINE.search(f) and len(line.strip()) < 160:
            name = collapse(line).rstrip(":").strip()
            name = re.sub(r"\s+(?:Rektörlüğünden|REKTÖRLÜĞÜNDEN|Rektörlüğü|REKTÖRLÜĞÜ)\s*:?$", "", name)
            if len(name) > 6:
                return name
    return None


_INST_KEY = re.compile(r"([a-z0-9][a-z0-9 .'\-]{1,80}?)\s+(universitesi|enstitusu)")


def institution_key(text: str) -> str | None:
    f = fold_line(text or "")[:3000]
    m = _INST_KEY.search(f)
    if not m:
        return None
    words = [w for w in m.group(1).split() if w not in {"t.c.", "tc", "t.c"}]
    return " ".join(words[-6:] + [m.group(2)])


# ---------------------------------------------------------------------------
# Sınıflandırma
# ---------------------------------------------------------------------------

def _rows_with_context(rows: list[list[str]]):
    """Satırları (gösterim metni, katlanmış metin, bölüm başlığı) olarak verir.

    Boş liste [] tablo sınırıdır. Tek dolu hücreli kısa satırlar ("VETERİNER
    FAKÜLTESİ") bölüm başlığı sayılır ve altındaki satırlara bağlam olur.
    """
    section_raw = ""
    section_f = ""
    for cells in rows:
        if not cells:
            section_raw = section_f = ""
            continue
        vals = [collapse(c) for c in cells if c and str(c).strip()]
        uniq = list(dict.fromkeys(vals))
        if not uniq:
            continue
        row_raw = " | ".join(uniq)
        row_f = strip_boilerplate(fold_line(row_raw))
        if len(uniq) == 1 and len(row_raw) < 90:
            section_raw, section_f = row_raw, row_f
        yield row_raw, row_f, section_raw, section_f, uniq


def classify(raw_text: str, rows: list[list[str]] | None = None, *, olasi: bool = True, myo: bool = True,
             kesin_only: bool = False) -> Result:
    """Belgeyi sınıflandırır. kesin_only=True yalnızca KESİN arar (MYO/OLASI kapalı)."""
    if kesin_only:
        olasi = myo = False
    res = Result()
    rows = rows or []
    raw_lines = split_lines(raw_text)
    joined = Joined([fold_line(l) for l in raw_lines])
    clean = strip_boilerplate(joined.text)

    pato = pato_spans(clean)
    res.pato_in_doc = bool(pato)
    res.vet_in_doc = has_vet(clean)

    hits: list[Hit] = []
    seen: set[str] = set()

    def add(level: str, snippet: str, cells: list[str] | None = None, section: str = "") -> None:
        snippet = collapse(snippet, 450)
        key = fold_line(snippet)[:160]
        if not snippet or key in seen:
            return
        seen.add(key)
        if cells:
            titles, unit = titles_from_cells(cells), unit_from_cells(cells, section)
        else:
            titles, unit = kadro_titles(fold_line(snippet)), unit_from_text(snippet)
        hits.append(Hit(level, snippet, titles, unit, strong=strong_pato(fold_line(snippet))))

    # 1) Tablo satırları
    for row_raw, row_f, sec_raw, sec_f, cells in _rows_with_context(rows):
        if not pato_spans(row_f):
            continue
        if has_vet(row_f):
            add(KESIN, row_raw, cells, sec_raw)
        elif sec_f and has_vet(sec_f):
            add(KESIN, f"{sec_raw} › {row_raw}", cells, sec_raw)

    # 2) Metin pencereleri (±3 satır) — tablo satırı bulunduysa onlar daha temiz, pencereye gerek yok.
    #    Program adı ("Patoloji Laboratuvar Teknikleri") komşu satırdaki "veteriner" ile eşleşmesin.
    prog = [(m.start(), m.end()) for m in PROGRAM_NAME.finditer(clean)]
    used_lines: set[int] = set()
    for s, _e in pato if not hits else []:
        if any(ps <= s < pe for ps, pe in prog):
            continue
        line = joined.line_of(s)
        if line in used_lines:
            continue
        ws, we = joined.span_of_lines(line - 3, line + 3)
        if has_vet(clean[ws:we]):
            used_lines.update(range(line - 2, line + 3))
            add(KESIN, " ".join(raw_lines[max(0, line - 2) : line + 3]))

    if hits:
        res.level = KESIN
        hits.sort(key=lambda h: not h.strong)  # asıl patoloji satırları önce (sıra korunur)
        res.hits = hits[:6]
        return res

    # 3) MYO'larda veteriner şartı yazmayan (ve tıbbi olmayan) patoloji kadroları
    if myo:
        for row_raw, row_f, sec_raw, sec_f, cells in _rows_with_context(rows):
            if (pato_spans(PROGRAM_NAME.sub(" ", row_f)) and MYO_CTX.search(row_f + " " + sec_f)
                    and not MEDICAL_REQ.search(row_f) and not NONVET_DEGREE.search(row_f)):
                add(MYO, row_raw if not sec_raw or MYO_CTX.search(row_f) else f"{sec_raw} › {row_raw}", cells, sec_raw)
        myo_lines: set[int] = set()
        for s, _e in pato if not hits else []:
            line = joined.line_of(s)
            if line in myo_lines:
                continue
            ws, we = joined.span_of_lines(line - 3, line + 3)
            win = clean[ws:we]
            ls, le = joined.span_of_lines(line - 1, line + 1)
            near = clean[ls:le]
            if (MYO_CTX.search(win) and pato_spans(PROGRAM_NAME.sub(" ", near))
                    and not MEDICAL_REQ.search(near) and not NONVET_DEGREE.search(near)):
                myo_lines.update(range(line - 2, line + 3))
                add(MYO, " ".join(raw_lines[max(0, line - 2) : line + 3]))
        if hits:
            res.level = MYO
            res.hits = hits[:5]
            return res

    if not olasi or not res.vet_in_doc:
        return res

    # 4) Belge düzeyi: OLASI (tıp fakültesi satırlarındaki patoloji sayılmaz)
    qual_lines: list[int] = []
    for s, _e in pato:
        line = joined.line_of(s)
        ls, le = joined.span_of_lines(line, line)
        ws, we = joined.span_of_lines(line - 2, line + 2)  # yakınında tıp fakültesi/tıbbi geçiyorsa insan patolojisi
        if MEDICAL_LINE.search(clean[ws:we]) or not pato_spans(PROGRAM_NAME.sub(" ", clean[ls:le])):
            continue
        if line not in qual_lines:
            qual_lines.append(line)
    row_qual = []
    for row_raw, row_f, _sr, _sf, _c in _rows_with_context(rows):
        if pato_spans(PROGRAM_NAME.sub(" ", row_f)) and not MEDICAL_LINE.search(row_f):
            row_qual.append(row_raw)
    if not qual_lines and not row_qual:
        return res

    res.level = OLASI
    for line in qual_lines[:2]:
        add(OLASI, "Patoloji: " + " ".join(raw_lines[max(0, line - 1) : line + 2]))
    for r in row_qual[:2]:
        add(OLASI, "Patoloji: " + r)
    vs = vet_spans(clean)
    if vs:
        vline = joined.line_of(vs[0][0])
        add(OLASI, "Veteriner: " + " ".join(raw_lines[max(0, vline - 1) : vline + 2]))
    res.hits = hits[:5]
    return res
