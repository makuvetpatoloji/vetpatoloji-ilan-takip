"""Komut satırı.

  python -m vetpato tara                 # normal saatlik tarama
  python -m vetpato tara --ilk-kurulum   # geriye dönük tarama + kurulum özeti
  python -m vetpato tara --kuru          # bildirim göndermeden dene (ekrana yazar)
  python -m vetpato test-bildirim        # kanalları dene
  python -m vetpato analiz DOSYA_VEYA_URL  # tek bir ilanı incele
  python -m vetpato analiz --ornek-gonder [URL...]  # ÖRNEK bildirimi yalnızca sahibe gönder
  python -m vetpato durum                # kaynak sağlığı ve son bildirimler
  python -m vetpato telegram-kimlik      # bota yazan sohbetlerin kimliklerini göster
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import date

from . import config as config_mod
from .extract import bytes_to_doc
from .matcher import classify, estimate_deadline, institution_name
from .messages import match_message, sample_of, test_message
from .net import Http
from .notify import Notifier
from .ocr import Ocr
from .runner import Runner, now_local
from .state import State
from .text import fold_line


# Son 30 günde bulunan gerçek ilanlar: ÖRNEK bildirimde yeni biçimi göstermek için
ORNEK_ILANLAR = [
    "https://www.resmigazete.gov.tr/ilanlar/eskiilanlar/2026/11/20261116-4-5.pdf",  # Atatürk — Profesör
    "https://www.resmigazete.gov.tr/ilanlar/eskiilanlar/2026/11/20261118-4-12.pdf",  # MAKÜ — Dr. Öğr. Üyesi
    "https://www.resmigazete.gov.tr/ilanlar/eskiilanlar/2026/11/20261110-4-8.pdf",  # Munzur — Öğr. Gör. (MYO)
]
_RG_TARIH = re.compile(r"(20\d{2})(\d{2})(\d{2})-4(?:-\d+)?\.(?:pdf|htm)", re.I)


def _rg_date(url: str) -> date | None:
    m = _RG_TARIH.search(url)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _site_incele(urls: list[str], all_links: bool = False) -> int:
    """Bir üniversite sitesinde sistemin neyi izleyeceğini gösterir (ayarlar.toml'u düzenlemeden önce)."""
    from .extract import decode_html, html_links, sniff
    from .sources.universiteler import discover_listing_pages, relevant

    http = Http(timeout=25, retries=1)

    def links_of(url: str) -> tuple[str, str] | tuple[None, str]:
        try:
            f = http.get(url, insecure_fallback=True)
        except Exception as e:  # noqa: BLE001
            return None, str(e)
        if sniff(f.data, url) != "html":
            return None, "HTML değil"
        return f.url, decode_html(f.data, f.content_type)

    for url in urls:
        final, html = links_of(url)
        if final is None:
            print(f"\n✗ {url}: {html}")
            continue
        pages = discover_listing_pages(html, final, limit=8)
        rel = [(u, t) for u, t in html_links(html, final) if relevant(u, t)]
        print(f"\n✓ {url} → {final}\n  bulunan ilan sayfaları: {pages or '-'}\n  ilgili bağlantı: {len(rel)}")
        for u, t in rel[:8]:
            print(f"    · {t[:70]} — {u}")
        if all_links:
            alll = html_links(html, final)
            print(f"  tüm bağlantılar ({len(alll)}), HTML {len(html)} karakter:")
            for u, t in alll[:80]:
                print(f"    ° {t[:60]} — {u}")
            if not alll:
                print("    " + " ".join(html.split())[:600])
        for p in pages:
            pf, ph = links_of(p)
            if pf is None:
                print(f"  ✗ {p}: {ph}")
                continue
            prel = [(u, t) for u, t in html_links(ph, pf) if relevant(u, t)]
            print(f"  → {pf}: {len(prel)} ilgili bağlantı")
            for u, t in prel[:8]:
                print(f"    · {t[:70]} — {u}")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="vetpato", description="Veteriner patoloji akademik ilan takibi")
    sub = p.add_subparsers(dest="komut", required=True)
    t = sub.add_parser("tara", help="kaynakları tara ve bildir")
    t.add_argument("--ilk-kurulum", action="store_true", help="kurulum taraması gibi geriye dönük tara")
    t.add_argument("--gun", type=int, default=None, help="Resmî Gazete'de geriye kaç gün bakılacak")
    t.add_argument("--kuru", action="store_true", help="bildirim gönderme, ekrana yaz")
    t.add_argument("--sadece", default="", help="virgülle kaynaklar: resmigazete,memurlar,universiteler")
    t.add_argument("--ayrintili", action="store_true")
    sub.add_parser("test-bildirim", help="bütün kanallara deneme mesajı gönder")
    a = sub.add_parser("analiz", help="dosyaları/URL'leri incele")
    a.add_argument("kaynak", nargs="*")
    a.add_argument("--ornek-gonder", action="store_true",
                   help="eşleşenleri ÖRNEK bildirim olarak yalnızca ilk kayıtlı sohbete (sahip) gönder")
    a.add_argument("--site", action="store_true",
                   help="adresleri üniversite sitesi olarak incele: bulunan ilan sayfaları ve izlenecek bağlantılar")
    a.add_argument("--tum", action="store_true", help="--site ile: sayfadaki bütün bağlantıları da yaz")
    sub.add_parser("durum", help="sağlık durumunu göster")
    sub.add_parser("telegram-kimlik", help="bota yazan sohbetlerin kimlikleri")
    hb = sub.add_parser("hata-bildir", help="(GitHub Actions) çalıştırma hata verince haber ver")
    hb.add_argument("--url", default="")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if getattr(args, "ayrintili", False) else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("urllib3").setLevel(logging.CRITICAL)
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    if args.komut == "hata-bildir":
        return _hata_bildir(args.url)
    cfg = config_mod.load()

    if args.komut == "tara":
        if args.gun:
            cfg.first_run_days = args.gun
            if not args.ilk_kurulum:
                cfg.rg_lookback_days = args.gun
        only = {x.strip() for x in args.sadece.split(",") if x.strip()} or None
        return Runner(cfg, dry_run=args.kuru, force_first=args.ilk_kurulum, only=only).run()

    if args.komut == "test-bildirim":
        state = State(cfg.state_path)
        n = Notifier(state)
        ch = n.channels()
        if not ch:
            print("Hiçbir bildirim kanalı tanımlı değil (TELEGRAM_BOT_TOKEN, NTFY_TOPIC veya e-posta ayarları).")
            return 1
        if "telegram" in ch:
            valid, info = n.bot_info()
            if not valid:
                print(f"Telegram anahtarı (TELEGRAM_BOT_TOKEN) geçersiz görünüyor: {info}")
                print("BotFather'ın verdiği token'ı boşluksuz ve eksiksiz yapıştırdığından emin ol.")
                return 1
            print(f"Telegram anahtarı geçerli. Bot: {info}")
            if not n.telegram_chats():
                import time

                print(f"Sohbet bulunamadı. {info} botuna Telegram'dan 'merhaba' yazmanı bekliyorum (en fazla 5 dakika)...")
                for _ in range(30):
                    time.sleep(10)
                    n._tg_chats = None
                    if n.telegram_chats():
                        print("Sohbet bulundu.")
                        break
                else:
                    print(f"5 dakikada mesaj gelmedi. Telegram'da {info} botunu açıp 'Başlat' de, 'merhaba' yaz ve tekrar dene.")
        ok = n.send(test_message())
        print(("Gönderildi: " if ok else "GÖNDERİLEMEDİ: ") + ", ".join(ch))
        if ok:
            sent, pending = n.flush()  # kanal yeni kurulduysa bekleyen mesajları da ilet
            if sent or pending:
                print(f"Bekleyen bildirimler: {sent} gönderildi, {pending} bekliyor")
        state.save()
        return 0 if ok else 1

    if args.komut == "analiz" and args.site:
        return _site_incele(args.kaynak, all_links=args.tum)
    if args.komut == "analiz":
        kaynaklar = args.kaynak or (ORNEK_ILANLAR if args.ornek_gonder else [])
        if not kaynaklar:
            print("İncelenecek dosya ya da adres ver.")
            return 1
        http = Http()
        ocr = Ocr(enabled=cfg.ocr_enabled)
        state = notifier = None
        if args.ornek_gonder:
            state = State(cfg.state_path)
            notifier = Notifier(state)
            if not notifier.channels():
                print("Hiçbir bildirim kanalı tanımlı değil (TELEGRAM_BOT_TOKEN, NTFY_TOPIC veya e-posta ayarları).")
                return 1
        sent = 0
        for src in kaynaklar:
            try:
                if os.path.exists(src):
                    data, url = open(src, "rb").read(), src
                else:
                    f = http.get(src)
                    data, url = f.data, src
            except Exception as e:  # noqa: BLE001
                print(json.dumps({"kaynak": src, "hata": str(e)}, ensure_ascii=False))
                continue
            doc = bytes_to_doc(data, url, ocr)
            res = classify(doc.text, doc.rows, olasi=cfg.notify_olasi, myo=cfg.notify_myo)
            dl, est = estimate_deadline(fold_line(doc.text), now_local(cfg).date())
            print(json.dumps({
                "kaynak": src, "tur": doc.kind, "sayfa": doc.pages, "tablo_satiri": len([r for r in doc.rows if r]),
                "ocr_gorsel": doc.ocr_images, "okunamadi": doc.unreadable,
                "kurum": institution_name(doc.text), "seviye": res.level,
                "unvanlar": res.titles, "birim": res.unit,
                "son_basvuru_bugun_yayimlandiysa": str(dl) + (" (tahmini)" if est else ""),
                "eslesmeler": [{"seviye": h.level, "metin": h.snippet} for h in res.hits],
            }, ensure_ascii=False, indent=2))
            if notifier is None:
                continue
            if not res.level:
                print(f"Eşleşme yok, örnek gönderilmedi: {src}")
                continue
            pub = _rg_date(src)
            if pub:
                dl, est = estimate_deadline(fold_line(doc.text), pub)
            msg = match_message(key=src, source="Resmî Gazete" if pub else "Analiz", url=src, result=res,
                                institution=institution_name(doc.text), published=pub, deadline=dl,
                                deadline_estimated=est)
            ok = notifier.send_owner(sample_of(msg))
            sent += ok
            print(("Örnek bildirim gönderildi: " if ok else "Örnek bildirim GÖNDERİLEMEDİ: ") + src)
        if state is not None:
            state.save()  # Telegram güncelleme sırası (parola/komut) kaybolmasın
            return 0 if sent else 1
        return 0

    if args.komut == "durum":
        state = State(cfg.state_path)
        d = state.data
        print(json.dumps({
            "kuruldu": d.get("kuruldu"), "kaynaklar": d.get("kaynak"),
            "bekleyen_bildirim": len(d.get("giden_kutusu", [])),
            "son_bildirilenler": d.get("bildirilen", [])[-10:],
            "rg_son_gunler": dict(sorted(d["rg"]["gun_durumu"].items())[-7:]),
            "universite_siteleri": d["sayfa"].get("son_ozet"),
            "incelenen_belge": len(d.get("goruldu", {})),
        }, ensure_ascii=False, indent=2))
        return 0

    if args.komut == "telegram-kimlik":
        n = Notifier(State(cfg.state_path))
        if not n.tg_token:
            print("TELEGRAM_BOT_TOKEN tanımlı değil.")
            return 1
        ids = n.discover_chats()
        print("Bulunan sohbet kimlikleri:", ", ".join(ids) if ids else "yok — önce bota Telegram'dan mesaj yaz.")
        return 0
    return 1


def _hata_bildir(run_url: str) -> int:
    """Ayar dosyası bozuk olsa bile çalışır; aynı uyarıyı 6 saatte bir en fazla bir kez gönderir."""
    from datetime import datetime, timedelta

    from .messages import Message, esc

    try:
        cfg = config_mod.load()
        state = State(cfg.state_path)
    except Exception as e:  # noqa: BLE001
        print("Ayarlar okunamadı:", e)
        state = State(os.environ.get("VETPATO_STATE", "data/durum.json"))
    last = state.data.get("son_hata_bildirimi")
    now = datetime.now()
    if last and now - datetime.fromisoformat(last) < timedelta(hours=6):
        print("Son 6 saatte zaten hata bildirimi gönderildi.")
        return 0
    head = "⚠️ Tarama çalıştırması hata verdi"
    body = ("Saatlik tarama hata ile bitti. Sistem bir sonraki saatte yeniden deneyecek; sorun sürerse "
            "6 saatte bir hatırlatılacak.")
    html = f"<b>{head}</b>\n{esc(body)}" + (f'\n🔗 <a href="{esc(run_url)}">Çalıştırma kaydını aç</a>' if run_url else "")
    msg = Message(id=f"h:{now.isoformat(timespec='minutes')}", kind="uyari", title=head, html=html,
                  text=f"{head}\n{body}\n{run_url}", url=run_url or None, priority="high")
    ok = Notifier(state).send(msg)
    state.data["son_hata_bildirimi"] = now.isoformat(timespec="minutes")
    try:
        state.save()
    except OSError:
        pass
    print("Hata bildirimi", "gönderildi" if ok else "GÖNDERİLEMEDİ")
    return 0
