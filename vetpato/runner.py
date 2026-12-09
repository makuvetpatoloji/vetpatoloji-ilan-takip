"""Tek bir tarama çalıştırması: kaynakları oku → belgeleri incele → bildir → durumu kaydet."""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone

from .config import Config
from .matcher import (
    KESIN,
    MYO,
    OLASI,
    SEVIYE_SIRASI,
    classify,
    estimate_deadline,
    institution_key,
    institution_name,
    looks_academic,
)
from .messages import (
    EMOJI,
    anomaly_alert,
    daily_summary,
    kadro_label,
    match_message,
    setup_summary,
    source_alert,
    source_recovered,
    unreadable_message,
)
from .net import FetchError, Http
from .notify import Notifier
from .ocr import Ocr
from .sources.base import Candidate, Context, SourceError
from .sources.memurlar import Memurlar
from .sources.resmigazete import ResmiGazete
from .sources.universiteler import Universiteler
from .state import State
from .text import fold_line

log = logging.getLogger("vetpato")

SEVIYE_ADI = {KESIN: "kesin", MYO: "MYO", OLASI: "olası"}


def now_local(cfg: Config) -> datetime:
    return datetime.now(timezone(timedelta(hours=cfg.tz_offset_hours))).replace(tzinfo=None, microsecond=0)


def _parse_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


class Runner:
    def __init__(self, cfg: Config, *, dry_run: bool = False, force_first: bool = False, only: set[str] | None = None):
        self.cfg = cfg
        self.state = State(cfg.state_path)
        self.now = now_local(cfg)
        self.first = force_first or not self.state.initialized
        self.http = Http(delay=cfg.http_delay)
        self.ocr = Ocr(enabled=cfg.ocr_enabled)
        self.notifier = Notifier(self.state, dry_run=dry_run)
        self.ctx = Context(now=self.now, first_run=self.first, cfg=cfg, state=self.state, http=self.http, ocr=self.ocr, log=log)
        # Süre sınırı: GitHub işi 50 dakikada kesilir; durumun kaydedilmesine zaman kalsın
        self.ctx.deadline = time.monotonic() + (cfg.first_run_minutes if self.first else cfg.run_minutes) * 60
        self.only = only
        self.found: list[dict] = []
        self.institutions: set[str] = set()
        self.failed_sources: list[str] = []
        self.ocr_missing = 0

    # ------------------------------------------------------------------ yardımcı
    def sources(self) -> list:
        cfg, ctx = self.cfg, self.ctx
        out: list = []
        if cfg.rg_enabled:
            out.append(ResmiGazete(ctx))
        if cfg.memurlar_enabled:
            out += [Memurlar(ctx, cat) for cat in cfg.memurlar_categories]
        if cfg.pages_enabled and cfg.pages:
            out.append(Universiteler(ctx))
        if self.only:
            out = [s for s in out if s.name in self.only or s.name.split("-")[0] in self.only]
        return out

    def _source_failed(self, src, err: str) -> None:
        st = self.state
        n = st.source_fail(src.name, err, self.now)
        self.failed_sources.append(src.display)
        log.error("%s okunamadı (%d. kez): %s", src.display, n, err)
        if n >= self.cfg.alert_after_failures and st.should_alert(src.name, self.now, self.cfg.alert_repeat_hours):
            s = st.source(src.name)
            self.notifier.queue(source_alert(name=src.display, failures=n, error=err, since=s.get("hata_baslangic")))

    # ------------------------------------------------------------------ belge
    def process(self, src, c: Candidate) -> None:
        st, now = self.state, self.now
        is_rg = src.name == "resmigazete"
        is_mem = src.name.startswith("memurlar")
        try:
            doc = c.fetch()
        except Exception as e:  # noqa: BLE001
            err = str(e) if isinstance(e, FetchError) else f"{type(e).__name__}: {e}"
            n = st.doc_failed(c.key, err, now)
            log.warning("Belge okunamadı (%d/6): %s — %s", n, c.url, err[:200])
            if n >= 6:
                if is_rg or is_mem:
                    self.notifier.queue(unreadable_message(key=c.key, source=c.source, url=c.url, title=c.title, reason=err))
                st.mark_seen(c.key, "okunamadi", c.source, now)
            return

        if is_rg and not c.meta.get("dizin"):
            st.inc("rg_belge")
        elif is_mem:
            st.inc("memurlar")
        elif not is_rg:
            st.inc("site_belge")
        if doc.ocr_images:
            st.inc("ocr_gorsel", doc.ocr_images)

        if doc.skipped:
            st.mark_seen(c.key, "rg-kapsadi" if "Gazete" in doc.skipped else "kapsam-disi", c.source, now)
            return

        head = fold_line(doc.text[:6000])
        academic = is_mem or looks_academic(head)
        ikey = institution_key(doc.text[:3000]) or institution_key(c.title)
        if academic and ikey:
            self.institutions.add(ikey)
            st.data.setdefault("kurum_izi", {}).setdefault("rg" if is_rg else ("mem" if is_mem else "site"), {})[ikey] = now.date().isoformat()
        if is_rg and academic and not c.meta.get("dizin"):
            st.inc("rg_akademik")
            if ikey and c.published:
                days = st.data.setdefault("kurum_izi_gun", {}).setdefault("rg", {}).setdefault(ikey, [])
                if c.published not in days:
                    days.append(c.published)
                    del days[:-10]
            gun = c.meta.get("gun")
            if gun:
                gd = st.data["rg"]["gun_durumu"].setdefault(gun, {})
                gd["akademik"] = gd.get("akademik", 0) + 1

        res = classify(doc.text, doc.rows, olasi=self.cfg.notify_olasi and not c.meta.get("olasi_yok"), myo=self.cfg.notify_myo)
        if res.level:
            self._notify_match(src, c, doc, res, ikey)
            return
        if doc.unreadable and (is_rg or is_mem):
            if self.ocr.available() or is_rg:
                self.notifier.queue(unreadable_message(key=c.key, source=c.source, url=c.url, title=c.title,
                                                       reason=doc.note or "Belgede okunabilir metin yok (taranmış/resim)."))
                st.mark_seen(c.key, "okunamadi", c.source, now)
            else:
                self.ocr_missing += 1
                st.mark_seen(c.key, "ocr-yok", c.source, now)
            return
        st.mark_seen(c.key, "yok", c.source, now)

    def _notify_match(self, src, c: Candidate, doc, res, ikey: str | None) -> None:
        st, now = self.state, self.now
        published = _parse_date(c.published) or _parse_date(doc.published)
        deadline, est = estimate_deadline(fold_line(doc.text), published)
        inst = institution_name(doc.text) or c.meta.get("universite") or c.title or None
        ikey = ikey or institution_key(inst or "")
        prev = st.recent_notified(ikey, now)
        duplicate_of = None
        if prev and prev.get("kaynak") != c.source and SEVIYE_SIRASI.get(prev.get("seviye"), 0) >= SEVIYE_SIRASI[res.level]:
            duplicate_of = prev.get("kaynak")
        still_open = deadline is None or deadline >= now.date()
        msg = match_message(key=c.key, source=c.source, url=c.url, result=res, institution=inst, published=published,
                            deadline=deadline, deadline_estimated=est, duplicate_of=duplicate_of, title=c.title,
                            expired=not still_open and not est)
        if self.first:
            self.found.append({"seviye": res.level, "kurum": inst or c.title or "?", "kadro": kadro_label(res.titles),
                               "tarih": published.strftime("%d.%m.%Y") if published else "?", "url": c.url})
            if still_open and not duplicate_of:
                self.notifier.queue(msg)  # başvurusu hâlâ açık olanları ayrıca bildir
        else:
            self.notifier.queue(msg)
        st.add_notified(ikey, c.key, c.source, res.level, now, name=inst or c.title or "", url=c.url,
                        kadro=kadro_label(res.titles) if res.titles else "",
                        published=published.isoformat() if published else "",
                        deadline=(deadline.isoformat() + ("~" if est else "")) if deadline else "")
        st.inc("eslesme")
        st.mark_seen(c.key, res.level, c.source, now, extra={"kurum": (inst or "")[:80]})
        log.info("EŞLEŞME [%s] %s — %s", SEVIYE_ADI[res.level], inst, c.url)
        for h in res.hits[:3]:
            log.info("    » %s", h.snippet[:300])

    # ------------------------------------------------------------------ denetimler
    def rg_anomalies(self) -> None:
        st, now = self.state, self.now
        rg = st.data["rg"]
        if "resmigazete" in [s for s in st.data["kaynak"] if st.data["kaynak"][s].get("ardisik_hata")]:
            return
        last = rg.get("son_anomali_uyarisi")
        if last and now - datetime.fromisoformat(last) < timedelta(hours=48):
            return
        gd = rg["gun_durumu"]
        today = now.date()
        past = sorted((d for d in gd if _parse_date(d) and _parse_date(d) < today), reverse=True)
        problem = None
        if len(past) >= 2 and all(gd[d].get("ilan", 0) == -1 for d in past[:2]):
            problem = ("Resmî Gazete'nin son iki günlük 'Çeşitli İlânlar' sayfası bulunamadı. Site adres yapısı değişmiş "
                       "olabilir; ilanlar şimdilik memurlar.net ve üniversite sitelerinden izleniyor.")
        last7 = [d for d in past if (today - _parse_date(d)).days <= 7]
        if not problem and len(last7) >= 5 and sum(gd[d].get("akademik", 0) for d in last7) == 0:
            problem = ("Son 7 günde Resmî Gazete'de hiç üniversite ilanı bulunamadı. Bu olağandışı; sayfa yapısı değişmiş "
                       "olabilir. memurlar.net ve üniversite siteleri izlenmeye devam ediyor.")
        if problem:
            rg["son_anomali_uyarisi"] = now.isoformat(timespec="minutes")
            self.notifier.queue(anomaly_alert(key=f"rg:{today.isoformat()}", text=problem))

    def health_notes(self) -> list[str]:
        st = self.state
        notes = []
        for name, s in st.data["kaynak"].items():
            if s.get("ardisik_hata"):
                notes.append(f"{name}: {s['ardisik_hata']} ardışık hata")
        names = {p.url: p.ad for p in self.cfg.pages}
        bad = [u for u, d in st.data["sayfa"].get("durum", {}).items()
               if u in names and d.get("ardisik_hata", 0) >= 3]
        if bad:
            notes.append(f"sitesine yurt dışından erişilemeyen {len(bad)} üniversite (ilanları Resmî Gazete ve "
                         "memurlar.net'ten izleniyor): " + ", ".join(names.get(u, u) for u in bad[:5])
                         + (" …" if len(bad) > 5 else ""))
        if st.data["giden_kutusu"]:
            notes.append(f"{len(st.data['giden_kutusu'])} bildirim gönderilemeyi bekliyor")
        if self.ocr_missing:
            notes.append(f"OCR yok: {self.ocr_missing} resimli ilan okunamadı")
        # memurlar'da görülüp Resmî Gazete'de görülmeyen kurumlar (ayrıştırıcı denetimi)
        iz = st.data.get("kurum_izi", {})
        rg_iz, mem_iz = iz.get("rg", {}), iz.get("mem", {})
        today = self.now.date()
        miss = []
        for k, d in mem_iz.items():
            dd = _parse_date(d)
            if dd and 1 <= (today - dd).days <= 6:
                r = _parse_date(rg_iz.get(k))
                if not r or abs((r - dd).days) > 7:
                    miss.append(k)
        if miss:
            notes.append("memurlar'da olup Resmî Gazete'de görülmeyen: " + ", ".join(miss[:4]))
        return notes

    def daily(self) -> None:
        cfg, st, now = self.cfg, self.state, self.now
        g = st.data["gunluk"]
        if cfg.daily_summary_hour < 0 or now.hour < cfg.daily_summary_hour or g.get("son_ozet") == now.date().isoformat():
            return
        recent = []
        for r in reversed(st.data["bildirilen"]):
            t = datetime.fromisoformat(r["t"])
            if now - t <= timedelta(days=30):
                recent.append(f"{EMOJI.get(r.get('seviye'), '•')} {r.get('ad') or (r.get('kurum') or '?').title()} ({t:%d.%m})")
        self.notifier.queue(daily_summary(day=now.date(), counters=dict(g["sayac"]), health=self.health_notes(),
                                          sites=st.data["sayfa"].get("son_ozet") if cfg.pages_enabled else None,
                                          recent=recent, silent=cfg.daily_summary_silent))
        g["son_ozet"] = now.date().isoformat()
        g["sayac"] = {}

    # ------------------------------------------------------------------ çalıştır
    def run(self) -> int:
        st, now = self.state, self.now
        log.info("Tarama başladı: %s (yerel saat)%s", now.isoformat(sep=" ", timespec="minutes"), " — İLK KURULUM" if self.first else "")
        if st.load_error:
            self.notifier.queue(anomaly_alert(key="durum", text=f"Durum dosyası bozuktu; yedeklenip sıfırlandı ({st.load_error})."))
        channels = self.notifier.channels()
        log.info("Bildirim kanalları: %s", ", ".join(channels) if channels else "YOK (mesajlar bekletilecek)")
        if "telegram" in channels and not self.notifier.dry:
            self.notifier.telegram_chats()  # bota gelen katılma/ayrılma mesajlarını her saat işle
        self.notifier.flush()
        st.inc("calisma")

        sources = self.sources()
        for src in sources:
            t0 = time.monotonic()
            try:
                cands = src.collect()
            except SourceError as e:
                self._source_failed(src, str(e))
                st.save()
                continue
            except Exception as e:  # noqa: BLE001
                log.exception("%s beklenmeyen hata", src.display)
                self._source_failed(src, f"{type(e).__name__}: {e}")
                st.save()
                continue
            rec = st.source_ok(src.name, now)
            if rec:
                self.notifier.queue(source_recovered(name=src.display, since=rec.get("hata_baslangic")))
            new = [c for c in cands if not st.is_seen(c.key)]
            done = 0
            for i, c in enumerate(new):
                if self.ctx.out_of_time():
                    log.warning("Süre doldu: %s için %d belge bir sonraki çalıştırmaya kaldı.", src.display, len(new) - done)
                    break
                if src.name == "resmigazete" and i % 30 == 0:
                    # Sonraki 30 belgeyi paralel indir (ayrıştırma sırayla yapılır)
                    self.http.prefetch([x.url for x in new[i : i + 30] if not x.meta.get("dizin")])
                self.process(src, c)
                done += 1
                if done % 25 == 0:
                    st.save()
            log.info("%s: %d aday, %d yeni incelendi (%.0f sn)", src.display, len(cands), len(new), time.monotonic() - t0)
            st.save()

        if self.cfg.rg_enabled and not self.only:
            self.rg_anomalies()
        if self.first:
            st.data["kuruldu"] = now.isoformat(timespec="minutes")
            self.notifier.queue(setup_summary(days=self.cfg.first_run_days, found=self.found, counters=dict(st.data["gunluk"]["sayac"]),
                                              sites=st.data["sayfa"].get("son_ozet") if self.cfg.pages_enabled else None,
                                              institutions=len(self.institutions)))
            st.data["gunluk"]["son_ozet"] = now.date().isoformat()
            st.data["gunluk"]["sayac"] = {}
        else:
            self.daily()

        sent, pending = self.notifier.flush()
        st.prune(now)
        st.save()
        ok = len(self.failed_sources) < max(1, len(sources)) and not (pending and channels)
        summary = f"gönderilen={sent} bekleyen={pending} hatalı_kaynak={','.join(self.failed_sources) or '-'} istek={self.http.requests_made}"
        log.info("Tarama bitti: %s", summary)
        self.notifier.ping(ok, summary)
        if pending and channels:
            return 2
        if sources and len(self.failed_sources) == len(sources):
            return 3
        return 0
