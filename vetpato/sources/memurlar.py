"""memurlar.net — Akademik İlanlar (Devlet) (yedek kaynak).

Resmî Gazete'den bağımsız ikinci bir yol: gazete sitesine erişilemezse ya da
ayrıştırıcısı bozulursa ilanlar buradan yakalanır. Site ilan tablolarını resim
olarak koyduğu için OCR ile okunur.
"""

from __future__ import annotations

import re
from datetime import date
from functools import partial

from ..extract import Doc, decode_html, html_to_doc, merge_docs, bytes_to_doc
from ..matcher import looks_academic
from ..net import FetchError
from ..text import fold_line
from .base import Candidate, Context, SourceError

DISPLAY = "memurlar.net"
_ID = re.compile(r"/ilan/(\d+)/[^/?#]+\.html", re.I)
_AYLAR = ["ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz", "agustos", "eylul", "ekim", "kasim", "aralik"]
_GIRIS = re.compile(r"ilan\s*giris\s*:?\s*(\d{1,2})\s+(" + "|".join(_AYLAR) + r")\s+(\d{4})")


class Memurlar:
    def __init__(self, ctx: Context, category: str = "akademik-ilanlar-devlet"):
        self.ctx = ctx
        self.base = ctx.cfg.memurlar_base.rstrip("/")
        self.category = category
        kisa = category.rsplit("-", 1)[-1]
        self.name = f"memurlar-{kisa}"
        self.display = f"{DISPLAY} ({'vakıf' if kisa == 'vakif' else kisa})"

    def list_url(self, n: int) -> str:
        return f"{self.base}/kategori/{self.category}/{n}.sayfa"

    @staticmethod
    def parse_listing(html: str, page_url: str) -> list[tuple[int, str, str]]:
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin

        soup = BeautifulSoup(html, "lxml")
        found: dict[int, tuple[str, str]] = {}
        for a in soup.find_all("a", href=True):
            m = _ID.search(a["href"])
            if not m:
                continue
            iid = int(m.group(1))
            url = urljoin(page_url, a["href"].split("#")[0])
            title = a.get_text(" ", strip=True) or a.get("title") or ""
            if iid not in found or len(title) > len(found[iid][1]):
                found[iid] = (url, title)
        return sorted(((i, u, t) for i, (u, t) in found.items()), reverse=True)

    def collect(self) -> list[Candidate]:
        ctx = self.ctx
        items: list[tuple[int, str, str]] = []
        max_pages = 1 if ctx.first_run else 3
        for n in range(1, max_pages + 1):
            try:
                f = ctx.http.get(self.list_url(n))
            except FetchError as e:
                if n == 1:
                    raise SourceError(str(e)) from None
                break
            page = self.parse_listing(decode_html(f.data, f.content_type), f.url)
            if n == 1 and not page:
                raise SourceError("ilan listesi boş geldi (sayfa yapısı değişmiş olabilir)")
            items += page
            if any(ctx.state.is_seen(f"mem:{i}") for i, _, _ in page):
                break
        seen_ids: set[int] = set()
        cands: list[Candidate] = []
        for iid, url, title in sorted(items, reverse=True):
            if iid in seen_ids:
                continue
            seen_ids.add(iid)
            if title and not looks_academic(fold_line(title)):
                continue  # kenar listelerindeki başka kategoriler
            cands.append(Candidate(key=f"mem:{iid}", source=self.display, url=url, title=title,
                                   fetch=partial(self._fetch_detail, url, iid)))
        if ctx.first_run:
            cands = cands[: ctx.cfg.memurlar_first_run_items]
        return cands

    def _fetch_detail(self, url: str, iid: int) -> Doc:
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin

        ctx = self.ctx
        f = ctx.http.get(url)
        html = decode_html(f.data, f.content_type)
        soup = BeautifulSoup(html, "lxml")
        imgs: list[str] = []
        for img in soup.find_all("img"):
            src = img.get("data-src") or img.get("src") or ""
            if f"/documents/{iid}/" in src or f"/advert/{iid}/" in src:
                u = urljoin(url, src)
                if u not in imgs:
                    imgs.append(u)
        attachments = []
        for a in soup.find_all("a", href=True):
            if re.search(r"\.(?:pdf|docx)(?:\?|$)", a["href"], re.I):
                u = urljoin(url, a["href"])
                if u not in attachments:
                    attachments.append(u)

        main = html_to_doc(html, clean_nav=True)
        docs = [main]
        unread = 0
        published = None
        m = _GIRIS.search(fold_line(main.text))
        if m:
            try:
                published = date(int(m.group(3)), _AYLAR.index(m.group(2)) + 1, int(m.group(1)))
            except ValueError:
                published = None
        covered = self._rg_covered(main.text, published)
        if imgs and covered:
            # Aynı kurumun aynı günkü ilanı Resmî Gazete'den zaten okundu; resimleri yeniden OCR'lamaya gerek yok
            doc = merge_docs(docs, kind="memurlar")
            doc.skipped = "Resmî Gazete'den okundu"
            doc.published = published.isoformat() if published else None
            return doc
        if imgs:
            if ctx.ocr.available():
                blobs = []
                for u in imgs[:40]:
                    try:
                        blobs.append(ctx.http.get(u).data)
                    except FetchError as e:
                        ctx.log.warning("memurlar görseli indirilemedi: %s", e)
                        unread += 1
                for txt in ctx.ocr.many(blobs):
                    docs.append(Doc(text=txt, kind="image", ocr_images=1, unreadable=len(txt.strip()) < 20))
            else:
                unread = len(imgs)
        for u in attachments[:4]:
            try:
                fa = ctx.http.get(u)
                docs.append(bytes_to_doc(fa.data, u, ctx.ocr))
            except FetchError as e:
                ctx.log.warning("memurlar eki indirilemedi: %s", e)
        doc = merge_docs(docs, kind="memurlar")
        doc.unreadable = bool(imgs) and unread >= len(imgs)
        doc.published = published.isoformat() if published else None
        doc.note = f"{len(imgs)} görsel" if imgs else ""
        return doc

    def _rg_covered(self, text: str, published: date | None) -> bool:
        """Bu kurumun bu tarihli ilanı Resmî Gazete katmanında okundu mu?"""
        from ..matcher import institution_key

        if not published:
            return False
        rg_state = self.ctx.state.source("resmigazete")
        if rg_state.get("ardisik_hata"):
            return False
        key = institution_key(text[:3000])
        iz = self.ctx.state.data.get("kurum_izi_gun", {}).get("rg", {}).get(key or "", [])
        return any(abs((date.fromisoformat(d) - published).days) <= 1 for d in iz)
