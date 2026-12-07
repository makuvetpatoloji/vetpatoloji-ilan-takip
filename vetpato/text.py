"""Türkçe metin normalleştirme ve hataya dayanıklı kelime arama.

Bütün karşılaştırmalar "katlanmış" (fold) metin üzerinde yapılır:
NFKC + Türkçe küçük harf (İ→i, I→ı) + aksan temizliği + ASCII (ı→i, ş→s ...).
Böylece "VETERİNER", "Veteriner", "veterıner", "Veteri̇ner" hepsi "veteriner" olur.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from functools import lru_cache

_ZERO_WIDTH = re.compile("[­​‌‍⁠﻿]")
_TR_UPPER = str.maketrans({"İ": "i", "I": "ı"})
_ASCII = str.maketrans({"ı": "i", "ğ": "g", "ü": "u", "ş": "s", "ö": "o", "ç": "c", "â": "a", "î": "i", "û": "u"})
_SPACES = re.compile(r"[ \t\f\v\xa0 -   　]+")


def fold_line(text: str) -> str:
    """Tek satırı karşılaştırma biçimine getirir (satır sonu içermemeli)."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = _ZERO_WIDTH.sub("", s)
    s = s.translate(_TR_UPPER).lower()
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.translate(_ASCII)
    return _SPACES.sub(" ", s)


def fold(text: str) -> str:
    """Çok satırlı metni katlar; satır sayısı korunur."""
    return "\n".join(fold_line(l) for l in split_lines(text))


def split_lines(text: str) -> list[str]:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def collapse(text: str, limit: int | None = None) -> str:
    """Görüntüleme için boşlukları sadeleştirir."""
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip()
    if limit and len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


class Joined:
    """Katlanmış satırları, satır sonu tirelerini birleştirerek tek metne çevirir.

    Bir eşleşmenin hangi satıra düştüğü `line_of(pos)` ile bulunur; böylece
    "Pato-\\nloji" gibi bölünmüş kelimeler de yakalanır ama asıl satırlar
    (gösterim için) kaybolmaz.
    """

    def __init__(self, folded_lines: list[str]):
        self.starts: list[int] = []
        parts: list[str] = []
        pos = 0
        n = len(folded_lines)
        for i, line in enumerate(folded_lines):
            self.starts.append(pos)
            stripped = line.rstrip()
            nxt = folded_lines[i + 1].lstrip() if i + 1 < n else ""
            if stripped.endswith("-") and nxt[:1].isalpha() and len(stripped) > 1 and stripped[-2].isalpha():
                seg = stripped[:-1]
            else:
                seg = line + "\n"
            parts.append(seg)
            pos += len(seg)
        self.text = "".join(parts)

    def line_of(self, pos: int) -> int:
        return max(0, bisect_right(self.starts, pos) - 1)

    def span_of_lines(self, first: int, last: int) -> tuple[int, int]:
        first = max(0, first)
        last = min(len(self.starts) - 1, last)
        start = self.starts[first]
        end = self.starts[last + 1] if last + 1 < len(self.starts) else len(self.text)
        return start, end


# ---------------------------------------------------------------------------
# Bulanık (OCR hatalarına dayanıklı) kelime karşılaştırma
# ---------------------------------------------------------------------------

def edit_distance(a: str, b: str, limit: int = 3) -> int:
    """Levenshtein uzaklığı; `limit`i aşınca erken çıkar."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            best = min(best, cur[j])
        if best > limit:
            return limit + 1
        prev = cur
    return prev[-1]


_TOKEN = re.compile(r"[a-z0-9]+")


@lru_cache(maxsize=50000)
def _fuzzy_token(token: str, kind: str) -> bool:
    if kind == "pato":
        if len(token) < 6 or len(token) > 13 or "patoloj" in token:
            return False
        for target in ("patoloji", "patolojisi", "patolog", "patolojik"):
            d = edit_distance(token, target, 2)
            if d <= 1 or (d == 2 and token.startswith("pat")):
                return True
        return False
    if kind == "vet":
        if len(token) < 7 or len(token) > 14 or "veteriner" in token:
            return False
        if not token.startswith("ve"):
            return False
        for target in ("veteriner", "veterinerlik", "veterinary"):
            if edit_distance(token, target, 2) <= 2:
                return True
        return False
    return False


def fuzzy_spans(text: str, kind: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _TOKEN.finditer(text) if _fuzzy_token(m.group(0), kind)]
