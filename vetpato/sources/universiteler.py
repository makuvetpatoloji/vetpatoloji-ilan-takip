"""Üniversitelerin kendi siteleri (ek kaynak).

Listedeki her üniversitenin ana sayfası izlenir. İlan sayfaları ("Akademik
İlanlar", "Personel İlanları", Personel Daire Başkanlığı sitesi...) ana
sayfadaki menülerden otomatik bulunur ve onlar da izlenir. Bu sayfalarda yeni
bir ilan bağlantısı çıkınca hedefi (sayfa + ekli PDF/DOCX/resim) okunur.

Bir sayfa ilk kez görüldüğünde mevcut bağlantıları "temel" kabul edilir; eski
duyurular için bildirim gelmez. Menülerden gelen gürültü olası eşleşme
üretmesin diye bu katmanda yalnızca KESİN ve MYO eşleşmeleri bildirilir
(Resmî Gazete katmanı zaten olası eşleşmeleri de bildirir).
"""

from __future__ import annotations

import hashlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import partial
from urllib.parse import unquote, urlparse

from ..extract import Doc, bytes_to_doc, decode_html, html_links, html_to_doc, merge_docs, sniff
from ..net import FetchError, Http
from ..text import fold_line
from .base import Candidate, Context, SourceError

DISPLAY = "Üniversite sitesi"

# İlanla ilgili bağlantı metni/adresi
REL = re.compile(
    r"ilan|kadro|alim|ogretim\s*(?:uyesi|elemani|gorevlisi)|arastirma\s*gorevlisi|"
    r"akademik\s*personel|patoloj"
)
NOT_REL = re.compile(
    r"sonuc|kesin\s*basari|on\s*degerlendirme|degerlendirme\s*tablo|mulakat|ihale|satis|kiralama|staj|erasmus|"
    r"farabi|mevlana|ogrenci|yatay\s*gecis|ders\s*program|sinav\s*program|mezuniyet|burs|kayit\s*yenileme|"
    r"kongre|sempozyum|surekli\s*isci|isci\s*alim|engelli\s*isci|guvenlik\s*gorevlisi|temizlik|sozlesmeli\s*personel|"
    r"4/?b|bilisim\s*personel|hemsire|saglik\s*personel|idari\s*personel|lisansustu|yuksek\s*lisans\s*ve\s*doktora\s*basvuru"
)
# İlan listesi sayfalarını bulmak için (ana sayfa menüleri)
LISTING = re.compile(
    r"\bilanlar\w*|akademik\s*(?:personel\s*)?(?:alim\s*)?ilan|personel\s*ilan|kadro\s*ilan|"
    r"personel\s*daire|\bpdb\b|is\s*ilan"
)
LISTING_NOT = re.compile(
    r"ihale|satis|kiralama|ogrenci|erasmus|staj|burs|kayit|mezun|basin|haber\b|edevlet|e-devlet|login|giris|"
    r"\bauth\b|oturum|basvuru\s*sistemi|redirect"
)
ATTACH = re.compile(r"\.(?:pdf|docx|jpe?g|png)(?:\?|$)", re.I)

_local = threading.local()


def relevant(url: str, text: str) -> bool:
    t = fold_line(f"{text} {unquote(url)}")
    return bool(REL.search(t)) and not NOT_REL.search(t)


def link_key(url: str) -> str:
    return "web:" + hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:16]


def registrable(host: str) -> str:
    host = (host or "").lower()
    parts = host.split(".")
    return ".".join(parts[-3:]) if host.endswith(".edu.tr") or host.endswith(".gov.tr") else ".".join(parts[-2:])


def discover_listing_pages(html: str, page_url: str, limit: int = 5) -> list[str]:
    dom = registrable(urlparse(page_url).hostname or "")
    out: list[str] = []
    for u, t in html_links(html, page_url):
        host = urlparse(u).hostname or ""
        if not dom or not host.endswith(dom) or ATTACH.search(u):
            continue
        ft = fold_line(f"{t} {unquote(urlparse(u).path)}")
        if LISTING.search(ft) and not LISTING_NOT.search(ft):
            if u.rstrip("/") != page_url.rstrip("/") and u not in out:
                out.append(u)
        if len(out) >= limit:
            break
    return out


class Universiteler:
    name = "universiteler"
    display = "Üniversite siteleri"

    def __init__(self, ctx: Context):
        self.ctx = ctx

    def due(self) -> bool:
        last = self.ctx.state.data["sayfa"].get("son_tarama")
        if not last or self.ctx.first_run:
            return True
        gap = self.ctx.now - datetime.fromisoformat(last)
        return gap >= timedelta(hours=self.ctx.cfg.pages_interval_hours) - timedelta(minutes=15)

    # ------------------------------------------------------------ paralel okuma
    def _http(self) -> Http:
        h = getattr(_local, "http", None)
        if h is None:
            h = Http(delay=self.ctx.cfg.http_delay, timeout=25, retries=2)
            _local.http = h
        return h

    def _get(self, url: str) -> tuple[bool, str, str]:
        try:
            f = self._http().get(url, insecure_fallback=True, retries=2, timeout=25)
        except FetchError as e:
            return False, url, str(e)
        except Exception as e:  # noqa: BLE001
            return False, url, f"{type(e).__name__}: {e}"
        if sniff(f.data, url) != "html":
            return True, f.url, ""
        return True, f.url, decode_html(f.data, f.content_type)

    def _fetch_all(self, urls: list[str]) -> list[tuple[bool, str, str]]:
        if not urls:
            return []
        with ThreadPoolExecutor(max_workers=8) as ex:
            return list(ex.map(self._get, urls))

    # ------------------------------------------------------------------ tarama
    def collect(self) -> list[Candidate]:
        ctx = self.ctx
        unis = ctx.cfg.pages
        if not unis or not self.due():
            return []
        st = ctx.state.data["sayfa"]
        kesif = st.setdefault("kesif", {})
        durum = st.setdefault("durum", {})
        baselined = set(st.get("temel_alinan", []))

        home = self._fetch_all([u.url for u in unis])
        watched: list[tuple[object, str, str]] = []  # (üniversite, sayfa_url, html)
        sub_jobs: list[tuple[object, str]] = []
        ok_unis = 0
        for uni, (ok, final, payload) in zip(unis, home):
            d = durum.setdefault(uni.url, {"ardisik_hata": 0, "son_hata": "", "son_basari": None})
            if not ok:
                d["ardisik_hata"] += 1
                d["son_hata"] = payload[:200]
                ctx.state.inc("site_hata")
                continue
            ok_unis += 1
            d.update({"ardisik_hata": 0, "son_hata": "", "son_basari": ctx.now.isoformat(timespec="minutes")})
            ctx.state.inc("site_ok")
            watched.append((uni, final, payload))
            rec = kesif.get(uni.url)
            stale = not rec or ctx.now - datetime.fromisoformat(rec["t"]) > timedelta(days=7)
            if stale and payload:
                rec = {"sayfalar": discover_listing_pages(payload, final), "t": ctx.now.isoformat(timespec="minutes")}
                kesif[uni.url] = rec
            for p in list(dict.fromkeys((rec or {}).get("sayfalar", []) + list(uni.ilan_sayfalari))):
                sub_jobs.append((uni, p))

        for (uni, p), (ok, final, payload) in zip(sub_jobs, self._fetch_all([p for _, p in sub_jobs])):
            if ok and payload:
                watched.append((uni, final, payload))
            elif not ok:
                ctx.log.info("İlan sayfası okunamadı (%s): %s", uni.ad, payload)
                rec = kesif.get(uni.url)
                if rec and p in rec.get("sayfalar", []):
                    rec["t"] = "2000-01-01T00:00"  # bir sonraki taramada yeniden keşfet

        cands: list[Candidate] = []
        seen_urls: set[str] = set()
        for uni, page_url, html in watched:
            links = [(u, t) for u, t in html_links(html, page_url) if relevant(u, t)]
            if page_url not in baselined:
                for u, _t in links:
                    if not ctx.state.is_seen(link_key(u)):
                        ctx.state.mark_seen(link_key(u), "temel", DISPLAY, ctx.now)
                baselined.add(page_url)
                continue
            new = [(u, t) for u, t in links if not ctx.state.is_seen(link_key(u)) and u not in seen_urls]
            if len(new) > 15:
                ctx.log.info("%s: %d yeni bağlantı (site yenilenmiş olabilir); ilk 15'i incelenecek", uni.ad, len(new))
                for u, _t in new[15:]:
                    ctx.state.mark_seen(link_key(u), "temel", DISPLAY, ctx.now)
                new = new[:15]
            for u, t in new:
                seen_urls.add(u)
                cands.append(Candidate(key=link_key(u), source=f"{DISPLAY}: {uni.ad}", url=u, title=t,
                                       fetch=partial(self._fetch, u), meta={"olasi_yok": True, "universite": uni.ad}))
        st["temel_alinan"] = sorted(baselined)
        st["son_tarama"] = ctx.now.isoformat(timespec="minutes")
        st["son_ozet"] = {"toplam": len(unis), "erisilen": ok_unis, "izlenen_sayfa": len(watched)}
        if unis and ok_unis == 0:
            raise SourceError(f"{len(unis)} üniversite sitesinin hiçbirine erişilemedi")
        return cands

    def _fetch(self, url: str) -> Doc:
        ctx = self.ctx
        f = ctx.http.get(url, insecure_fallback=True, retries=2)
        if sniff(f.data, url) != "html":
            return bytes_to_doc(f.data, url, ctx.ocr, content_type=f.content_type)
        html = decode_html(f.data, f.content_type)
        docs = [html_to_doc(html, clean_nav=True)]
        for u, _t in html_links(html, f.url):
            if len(docs) >= 6:
                break
            if ATTACH.search(u):
                try:
                    fa = ctx.http.get(u, insecure_fallback=True, retries=2)
                    docs.append(bytes_to_doc(fa.data, u, ctx.ocr, content_type=fa.content_type))
                except FetchError as e:
                    ctx.log.warning("Ek indirilemedi: %s", e)
        return merge_docs(docs, kind="site")
