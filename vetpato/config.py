"""ayarlar.toml dosyasını okur. Ortam değişkenleri bazı ayarları ezebilir (testler için)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None  # type: ignore


@dataclass
class Page:
    ad: str
    url: str
    ilan_sayfalari: list[str] = field(default_factory=list)
    tur: str = ""


@dataclass
class Config:
    root: str
    state_path: str
    tz_offset_hours: int = 3
    # Resmî Gazete
    rg_enabled: bool = True
    rg_base: str = "https://www.resmigazete.gov.tr"
    rg_lookback_days: int = 3
    first_run_days: int = 14
    # memurlar.net
    memurlar_enabled: bool = True
    memurlar_base: str = "https://ilan.memurlar.net"
    memurlar_categories: list[str] = field(default_factory=lambda: ["akademik-ilanlar-devlet", "akademik-ilanlar-vakif"])
    memurlar_first_run_items: int = 15
    ocr_enabled: bool = True
    # Üniversite siteleri
    pages_enabled: bool = True
    pages_interval_hours: float = 1.0
    pages: list[Page] = field(default_factory=list)
    # Eşleşme / bildirim
    notify_olasi: bool = True
    notify_myo: bool = True
    alert_after_failures: int = 3
    alert_repeat_hours: float = 12.0
    daily_summary_hour: int = 9  # -1: kapalı
    daily_summary_silent: bool = True
    http_delay: float = 0.6
    run_minutes: float = 30.0  # normal çalıştırma süre sınırı
    first_run_minutes: float = 42.0  # ilk kurulum süre sınırı


def load(path: str | None = None) -> Config:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = path or os.environ.get("VETPATO_AYARLAR") or os.path.join(root, "ayarlar.toml")
    raw: dict = {}
    if os.path.exists(path):
        if tomllib is None:
            raise RuntimeError("Python 3.11 veya üstü gerekli (tomllib).")
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    g = raw.get("genel", {})
    rg = raw.get("resmi_gazete", {})
    mem = raw.get("memurlar", {})
    sf = raw.get("universite_siteleri", {})
    es = raw.get("eslesme", {})
    bl = raw.get("bildirim", {})

    state_path = os.environ.get("VETPATO_STATE") or os.path.join(root, g.get("durum_dosyasi", "data/durum.json"))
    cfg = Config(root=root, state_path=state_path)
    cfg.tz_offset_hours = int(g.get("saat_dilimi_utc_farki", cfg.tz_offset_hours))
    cfg.http_delay = float(g.get("istekler_arasi_bekleme_sn", cfg.http_delay))

    cfg.rg_enabled = bool(rg.get("etkin", True))
    cfg.rg_lookback_days = int(rg.get("her_taramada_geriye_gun", cfg.rg_lookback_days))
    cfg.first_run_days = int(rg.get("ilk_kurulumda_geriye_gun", cfg.first_run_days))
    cfg.rg_base = os.environ.get("VETPATO_RG_BASE") or rg.get("adres", cfg.rg_base)

    cfg.memurlar_enabled = bool(mem.get("etkin", True))
    cfg.memurlar_categories = list(mem.get("kategoriler", cfg.memurlar_categories))
    cfg.memurlar_base = os.environ.get("VETPATO_MEMURLAR_BASE") or mem.get("adres", cfg.memurlar_base)
    cfg.ocr_enabled = bool(mem.get("ocr", True))
    cfg.memurlar_first_run_items = int(mem.get("ilk_kurulumda_incelenecek_ilan", cfg.memurlar_first_run_items))

    cfg.pages_enabled = bool(sf.get("etkin", True))
    cfg.pages_interval_hours = float(sf.get("kac_saatte_bir", cfg.pages_interval_hours))
    cfg.pages = [
        Page(p["ad"], p["url"], list(p.get("ilan_sayfalari", [])), p.get("tur", ""))
        for p in raw.get("universite", [])
        if p.get("url")
    ]
    if os.environ.get("VETPATO_SAYFALAR"):
        # test/yerel deneme: "ad|url;ad|url"
        cfg.pages = [Page(*x.split("|", 1)) for x in os.environ["VETPATO_SAYFALAR"].split(";") if "|" in x]

    cfg.notify_olasi = bool(es.get("olasi_eslesmeleri_bildir", True))
    cfg.notify_myo = bool(es.get("myo_patoloji_kadrolarini_bildir", True))

    cfg.alert_after_failures = int(bl.get("kac_hatada_uyar", cfg.alert_after_failures))
    cfg.alert_repeat_hours = float(bl.get("uyari_tekrar_saat", cfg.alert_repeat_hours))
    cfg.daily_summary_hour = int(bl.get("gunluk_ozet_saati", cfg.daily_summary_hour))
    cfg.daily_summary_silent = bool(bl.get("gunluk_ozet_sessiz", True))
    return cfg
