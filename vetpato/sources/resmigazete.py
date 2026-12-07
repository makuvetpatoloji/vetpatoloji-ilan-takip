"""Resmî Gazete — İlan Bölümü / Çeşitli İlânlar (ana kaynak).

Devlet üniversiteleri öğretim üyesi, öğretim görevlisi ve araştırma görevlisi
ilanlarını Resmî Gazete'de yayımlamak zorundadır. Gazete her gece 00:00'da çıkar.

Adresler:
  Günün Çeşitli İlânlar dizini : /ilanlar/eskiilanlar/YYYY/MM/YYYYMMDD-4.htm
  Tek tek ilanlar              : /ilanlar/eskiilanlar/YYYY/MM/YYYYMMDD-4-N.pdf
  Fihrist (mükerrer sayılar)   : /fihrist?tarih=YYYY-MM-DD[&mukerrer=N]
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from functools import partial
from urllib.parse import urljoin

from ..extract import Doc, bytes_to_doc, decode_html, html_links, html_to_doc
from ..matcher import has_vet, looks_academic, pato_spans
from ..net import FetchError
from ..text import fold_line
from .base import Candidate, Context, SourceError

DISPLAY = "Resmî Gazete"


def want_tables(folded_text: str) -> bool:
    """Tablo çıkarımı (pahalı) yalnızca akademik ya da vet+patoloji içeren belgelerde."""
    head = folded_text[:4000]
    return looks_academic(head) or (bool(pato_spans(folded_text)) and has_vet(folded_text))


class ResmiGazete:
    name = "resmigazete"
    display = DISPLAY

    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.base = ctx.cfg.rg_base.rstrip("/")

    # ------------------------------------------------------------------
    def days_to_check(self) -> list[date]:
        ctx = self.ctx
        today = ctx.now.date()
        n = ctx.cfg.first_run_days if ctx.first_run else ctx.cfg.rg_lookback_days
        days = {today - timedelta(days=i) for i in range(max(1, n))}
        rg = ctx.state.data["rg"]
        for d in rg.get("bekleyen_gunler", []):
            try:
                days.add(date.fromisoformat(d))
            except ValueError:
                pass
        last = rg.get("son_tam_tarama")
        if last and not ctx.first_run:
            gap = (today - datetime.fromisoformat(last).date()).days
            for i in range(min(gap + 1, 30)):
                days.add(today - timedelta(days=i))
        lo = today - timedelta(days=max(45, ctx.cfg.first_run_days))
        return sorted(d for d in days if lo <= d <= today)

    def index_urls(self, d: date) -> list[str]:
        urls = [f"{self.base}/ilanlar/eskiilanlar/{d:%Y}/{d:%m}/{d:%Y%m%d}-4.htm"]
        today = self.ctx.now.date()
        known = self.ctx.state.data["rg"]["gun_durumu"].get(d.isoformat())
        if known and d < today - timedelta(days=1):
            return urls
        # Fihrist: ana sayı (numaralandırma değişirse) + bugün/dün için mükerrer sayılar
        max_muk = 3 if d >= today - timedelta(days=1) else 0
        for muk in range(0, max_muk + 1):
            u = f"{self.base}/fihrist?tarih={d:%Y-%m-%d}" + (f"&mukerrer={muk}" if muk else "")
            try:
                f = self.ctx.http.get(u, allow_404=True, allow_redirects=False, retries=2, timeout=25)
            except FetchError as e:
                self.ctx.log.info("Fihrist okunamadı (önemsiz, dizin doğrudan deneniyor): %s", e)
                break
            if f is None or 300 <= f.status < 400 or not f.data:
                break  # o gün/mükerrer yok
            html = decode_html(f.data, f.content_type)
            for url, text in html_links(html, u):
                if "/ilanlar/" in url and (re.search(r"-4\.html?$", url) or "cesitli" in fold_line(text)):
                    if url not in urls:
                        urls.append(url)
        return urls

    @staticmethod
    def parse_index(html: str, index_url: str) -> list[tuple[str, str]]:
        """Dizindeki ilan bağlantıları: [(url, başlık)]."""
        stem = index_url.rsplit("/", 1)[-1].split("?")[0].rsplit(".", 1)[0]
        own = re.compile(re.escape(stem) + r"-(\d+)\.(?:pdf|html?)$", re.I)
        generic = re.compile(r"-4-(\d+)\.(?:pdf|html?)$", re.I)
        found: dict[str, tuple[str, str]] = {}
        for url, text in html_links(html, index_url):
            fn = url.rsplit("/", 1)[-1].split("?")[0]
            if own.search(fn) or generic.search(fn):
                found.setdefault(url, (url, text))
        for m in re.finditer(r"""href\s*=\s*["']([^"']*?-\d+\.(?:pdf|html?))["']""", html, re.I):
            url = urljoin(index_url, m.group(1).strip())
            fn = url.rsplit("/", 1)[-1]
            if own.search(fn) or generic.search(fn):
                found.setdefault(url, (url, ""))
        # Aynı ilanın hem .pdf hem .htm'i varsa tek aday: PDF'i tercih et
        by_stem: dict[str, tuple[str, str]] = {}
        for url, text in found.values():
            s = url.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            if s not in by_stem or url.lower().endswith(".pdf"):
                by_stem[s] = (url, text or by_stem.get(s, ("", ""))[1])
        return sorted(by_stem.values(), key=lambda x: _num(x[0]))

    # ------------------------------------------------------------------
    def collect(self) -> list[Candidate]:
        ctx = self.ctx
        rg = ctx.state.data["rg"]
        cands: list[Candidate] = []
        errors: list[str] = []
        ok_days = 0
        pending = set(rg.get("bekleyen_gunler", []))
        days = self.days_to_check()
        ctx.log.info("Resmî Gazete: %d gün kontrol ediliyor (%s → %s)", len(days), days[0], days[-1])
        for d in days:
            iso = d.isoformat()
            if ctx.out_of_time():
                pending.add(iso)  # süre doldu: bu gün bir sonraki çalıştırmada taranacak
                errors.append(f"{iso}: süre doldu")
                continue
            day_links = 0
            day_found_index = False
            day_error = None
            for iu in self.index_urls(d):
                try:
                    f = ctx.http.get(iu, allow_404=True)
                except FetchError as e:
                    day_error = str(e)
                    continue
                if f is None:
                    continue
                day_found_index = True
                html = decode_html(f.data, f.content_type)
                links = self.parse_index(html, iu)
                day_links += len(links)
                stem = iu.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                for url, title in links:
                    key = "rg:" + url.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                    cands.append(Candidate(key=key, source=DISPLAY, url=url, title=title, published=iso,
                                           fetch=partial(self._fetch, url), meta={"gun": iso}))
                # Dizin sayfasının kendi metni (bazı ilanlar doğrudan sayfada olabilir)
                cands.append(Candidate(key=f"rg:{stem}#metin", source=DISPLAY, url=iu, title="Çeşitli İlânlar",
                                       published=iso, fetch=partial(self._inline, html), meta={"gun": iso, "dizin": True}))
            if day_error and not day_found_index:
                errors.append(f"{iso}: {day_error}")
                pending.add(iso)
                continue
            ok_days += 1
            pending.discard(iso)
            st = rg["gun_durumu"].setdefault(iso, {})
            st["ilan"] = day_links if day_found_index else -1
            st["kontrol"] = ctx.now.isoformat(timespec="minutes")
            st.setdefault("akademik", 0)
        rg["bekleyen_gunler"] = sorted(pending)
        if errors and ok_days == 0:
            raise SourceError("; ".join(errors[:3]))
        if errors:
            ctx.warnings.append(f"Resmî Gazete: {len(errors)} gün okunamadı, sonraki taramada yeniden denenecek")
        else:
            rg["son_tam_tarama"] = ctx.now.isoformat(timespec="minutes")
        return cands

    def _fetch(self, url: str) -> Doc:
        f = self.ctx.http.get(url)
        doc = bytes_to_doc(f.data, url, self.ctx.ocr, content_type=f.content_type)
        folded = fold_line(doc.text[:5000])
        if not looks_academic(folded) and not (pato_spans(fold_line(doc.text)) and has_vet(fold_line(doc.text))):
            doc.skipped = "akademik değil"
        return doc

    @staticmethod
    def _inline(html: str) -> Doc:
        doc = html_to_doc(html)
        return doc


def _num(url: str) -> int:
    m = re.search(r"-(\d+)\.(?:pdf|html?)$", url, re.I)
    return int(m.group(1)) if m else 0
