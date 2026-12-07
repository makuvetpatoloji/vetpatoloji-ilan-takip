"""Uçtan uca test: sahte Resmî Gazete + memurlar.net + üniversite sitesi + Telegram sunucusu."""

import json
import os
import shutil
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fixtures import MED_FACULTY, VET_FACULTY, rg_ilan_pdf, table_image_png

HAS_TESS = shutil.which("tesseract") is not None


def tr_today():
    return datetime.now(timezone(timedelta(hours=3))).date()


class World:
    """Sahte internet: yol -> (durum, içerik türü, gövde)."""

    def __init__(self):
        self.routes: dict[str, tuple[int, str, bytes]] = {}
        self.telegram: list[dict] = []
        self.telegram_fail = False
        self.lock = threading.Lock()

    def set(self, path, body, ctype="text/html; charset=utf-8", status=200):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.routes[path] = (status, ctype, body)


def make_handler(world: World):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, ctype, body, headers=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path
            if path.startswith("/rg/fihrist"):
                return self._send(302, "text/html", b"", {"Location": "/rg/"})
            if path.startswith("/tg/botTEST/getUpdates"):
                body = json.dumps({"ok": True, "result": [{"update_id": 1, "message": {"chat": {"id": 4242}, "text": "merhaba"}}]})
                return self._send(200, "application/json", body.encode())
            r = world.routes.get(path)
            if r is None:
                return self._send(404, "text/html", b"not found")
            self._send(*r)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(n) or b"{}")
            if self.path.startswith("/tg/botTEST/sendMessage"):
                if world.telegram_fail:
                    return self._send(500, "application/json", b'{"ok":false}')
                with world.lock:
                    world.telegram.append(data)
                return self._send(200, "application/json", b'{"ok":true}')
            self._send(404, "text/plain", b"")

    return H


@pytest.fixture()
def env(tmp_path, monkeypatch):
    world = World()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(world))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    ayar = tmp_path / "ayarlar.toml"
    ayar.write_text(
        '[genel]\nistekler_arasi_bekleme_sn = 0\n[resmi_gazete]\nher_taramada_geriye_gun = 2\nilk_kurulumda_geriye_gun = 2\n'
        '[bildirim]\ngunluk_ozet_saati = -1\nkac_hatada_uyar = 2\n[universite_siteleri]\nkac_saatte_bir = 0\n'
        f'[[universite]]\nad = "Test Üniversitesi"\nurl = "{base}/uni/"\n',
        encoding="utf-8",
    )
    for k, v in {
        "VETPATO_AYARLAR": str(ayar),
        "VETPATO_STATE": str(tmp_path / "durum.json"),
        "VETPATO_RG_BASE": f"{base}/rg",
        "VETPATO_MEMURLAR_BASE": base,
        "TELEGRAM_BOT_TOKEN": "TEST",
        "TELEGRAM_API_BASE": f"{base}/tg",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    yield world, base, tmp_path
    srv.shutdown()


def rg_index(day, n_items):
    links = "".join(f'<p><a href="{day:%Y%m%d}-4-{i}.pdf">İlan {i}</a></p>' for i in range(1, n_items + 1))
    html = f"<html><head><meta charset='windows-1254'></head><body><h1>ÇEŞİTLİ İLÂNLAR</h1>{links}</body></html>"
    return html.encode("windows-1254")


def simple_pdf(lines):
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    from fixtures import _styles
    import io

    st, _h = _styles()
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build([Paragraph(l, st) for l in lines])
    return buf.getvalue()


def _dump(world, label):
    path = os.environ.get("E2E_DUMP")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for m in world.telegram:
                f.write(f"\n######## {label} (sessiz={m.get('disable_notification')})\n{m['text']}\n")


def run(*args):
    from vetpato.cli import main

    return main(["tara", *args])


@pytest.mark.skipif(not HAS_TESS, reason="tesseract yok")
def test_full_flow(env):
    world, base, tmp = env
    today = tr_today()
    yday = today - timedelta(days=1)
    d = lambda day: f"/rg/ilanlar/eskiilanlar/{day:%Y}/{day:%m}/{day:%Y%m%d}"

    # --- Resmî Gazete: dün 2 ilan (veteriner patoloji + belediye), bugün 1 ilan (tıp patoloji + muafiyet)
    world.set(d(yday) + "-4.htm", rg_index(yday, 2), "text/html")
    world.set(d(yday) + "-4-1.pdf", rg_ilan_pdf("Burdur Mehmet Akif Ersoy Üniversitesi", [MED_FACULTY, VET_FACULTY]), "application/pdf")
    world.set(d(yday) + "-4-2.pdf", simple_pdf(["Burdur Belediye Başkanlığından:", "Taşınmaz satış ilanı. Patoloji yok."]), "application/pdf")
    world.set(d(today) + "-4.htm", rg_index(today, 1), "text/html")
    world.set(d(today) + "-4-1.pdf", rg_ilan_pdf("Kütahya Sağlık Bilimleri Üniversitesi", [MED_FACULTY]), "application/pdf")

    # --- memurlar.net: devlet kategorisinde 2 ilan (biri resimli veteriner patoloji), vakıf kategorisi boş olmayan liste
    world.set("/kategori/akademik-ilanlar-devlet/1.sayfa",
              '<a href="/ilan/900/siirt-universitesi-ogretim-elemani-alim-ilani.html">Siirt Üniversitesi Öğretim Elemanı Alım İlanı</a>'
              '<a href="/ilan/899/ege-universitesi-ogretim-uyesi-alim-ilani.html">Ege Üniversitesi Öğretim Üyesi Alım İlanı</a>'
              '<div class="sidebar"><a href="/ilan/50/zabita-alimi.html">Belediye Zabıta Alımı</a></div>')
    world.set("/ilan/900/siirt-universitesi-ogretim-elemani-alim-ilani.html",
              '<html><body><nav>Veteriner Hekim alımı</nav><h1>Siirt Üniversitesi Öğretim Elemanı Alım İlanı</h1>'
              '<p>İlan Giriş : 06 Aralık 2026 00:20</p><p>Siirt Üniversitesi Rektörlüğünden:</p>'
              '<img src="/common/job/advert/documents/900/2_000001.png"></body></html>')
    world.set("/common/job/advert/documents/900/2_000001.png",
              table_image_png(["BİRİM | ANABİLİM DALI | UNVAN", "Veteriner Fakültesi | Patoloji | Arş. Gör. | 1"]), "image/png")
    world.set("/ilan/899/ege-universitesi-ogretim-uyesi-alim-ilani.html",
              "<html><body><p>Ege Üniversitesi Rektörlüğünden:</p><p>Mühendislik Fakültesi Bilgisayar Dr. Öğr. Üyesi</p></body></html>")
    world.set("/kategori/akademik-ilanlar-vakif/1.sayfa",
              '<a href="/ilan/800/biruni-universitesi-ogretim-uyesi-alim-ilani.html">Biruni Üniversitesi Öğretim Üyesi Alım İlanı</a>')
    world.set("/ilan/800/biruni-universitesi-ogretim-uyesi-alim-ilani.html",
              "<html><body><p>Biruni Üniversitesi Rektörlüğünden:</p><p>Tıp Fakültesi Kardiyoloji</p></body></html>")

    # --- Üniversite sitesi: ana sayfa menüsünden ilan sayfası keşfedilecek
    world.set("/uni/", '<html><body><nav><a href="/uni/ilanlar">Akademik İlanlar</a><a href="/uni/patoloji">Patoloji ABD</a></nav>'
                       '<a href="/uni/duyuru/eski-ilan">Eski Araştırma Görevlisi Alım İlanı</a></body></html>')
    world.set("/uni/ilanlar", '<html><body><a href="/uni/duyuru/eski-ilan">Eski Araştırma Görevlisi Alım İlanı</a></body></html>')

    # ================= 1. çalıştırma: ilk kurulum
    assert run() == 0
    _dump(world, "1-ilk-kurulum")
    msgs = world.telegram
    texts = [m["text"] for m in msgs]
    assert all(m["chat_id"] == "4242" for m in msgs)  # sohbet kimliği getUpdates'ten bulundu
    kurulum = [t for t in texts if "kuruldu" in t]
    assert len(kurulum) == 1
    assert "Burdur Mehmet Akif Ersoy" in kurulum[0] and "Siirt" in kurulum[0]
    matches = [t for t in texts if "VETERİNER PATOLOJİ İLANI" in t]
    assert any("Burdur Mehmet Akif Ersoy" in t and "Dr. Öğretim Üyesi" in t for t in matches)  # RG, birleşik hücre
    assert any("Siirt" in t for t in matches)  # memurlar.net, OCR
    assert not any("Kütahya" in t for t in texts)  # tıbbi patoloji + muafiyet: bildirim yok
    state = json.loads((tmp / "durum.json").read_text(encoding="utf-8"))
    assert state["goruldu"][f"rg:{yday:%Y%m%d}-4-2"]["s"] == "kapsam-disi"
    assert state["goruldu"][f"rg:{today:%Y%m%d}-4-1"]["s"] == "yok"
    assert "telegram_sohbet" in state and "4242" not in json.dumps(state)  # kimlik şifreli saklanıyor
    assert state["sayfa"]["kesif"][f"{base}/uni/"]["sayfalar"] == [f"{base}/uni/ilanlar"]

    # ================= 2. çalıştırma: yeni ilanlar
    world.telegram.clear()
    world.set(d(today) + "-4.htm", rg_index(today, 2), "text/html")
    world.set(d(today) + "-4-2.pdf", simple_pdf([
        "Gümüşhane Üniversitesi Rektörlüğünden:", "ÖĞRETİM ELEMANI ALIM İLANI",
        "Kelkit Aydın Doğan Meslek Yüksekokulu Tıbbi Hizmetler ve Teknikler Bölümü Patoloji Laboratuvar Teknikleri Programı "
        "Öğr. Gör. 1 Patoloji alanında doktora yapmış olmak."]), "application/pdf")
    world.set("/uni/ilanlar", '<html><body><a href="/uni/duyuru/eski-ilan">Eski Araştırma Görevlisi Alım İlanı</a>'
                              '<a href="/uni/duyuru/yeni.pdf">Öğretim Üyesi Alım İlanı (Veteriner Fakültesi)</a></body></html>')
    world.set("/uni/duyuru/yeni.pdf", rg_ilan_pdf("Test Üniversitesi", [VET_FACULTY]), "application/pdf")
    world.telegram_fail = True  # Telegram geçici olarak çöktü
    assert run() == 2  # bildirim gönderilemedi → hata kodu (GitHub e-posta atar)
    state = json.loads((tmp / "durum.json").read_text(encoding="utf-8"))
    assert len(state["giden_kutusu"]) == 2
    world.telegram_fail = False

    # ================= 3. çalıştırma: bekleyenler gönderilir, memurlar çöker
    world.set("/kategori/akademik-ilanlar-devlet/1.sayfa", "hata", status=500)
    assert run() == 0
    _dump(world, "3-bekleyenler")
    texts = [m["text"] for m in world.telegram]
    assert any("MYO PATOLOJİ KADROSU" in t and "Gümüşhane" in t for t in texts)
    assert any("VETERİNER PATOLOJİ İLANI" in t and "Test Üniversitesi" in t for t in texts)
    assert not any("Eski Araştırma" in t for t in texts)  # temel alınan eski duyuru bildirilmez
    assert not any("Kaynak okunamıyor" in t for t in texts)  # 1. hata: henüz uyarı yok

    world.telegram.clear()
    assert run() == 0  # 2. ardışık hata → uyarı
    _dump(world, "4-uyari")
    assert any("Kaynak okunamıyor: memurlar.net (devlet)" in m["text"] for m in world.telegram)

    world.telegram.clear()
    world.set("/kategori/akademik-ilanlar-devlet/1.sayfa",
              '<a href="/ilan/900/siirt-universitesi-ogretim-elemani-alim-ilani.html">Siirt Üniversitesi Öğretim Elemanı Alım İlanı</a>')
    assert run() == 0
    assert any("yeniden okunuyor" in m["text"] for m in world.telegram)
