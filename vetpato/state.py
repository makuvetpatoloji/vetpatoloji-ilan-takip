"""Kalıcı durum dosyası (data/durum.json).

GitHub Actions her çalıştırmadan sonra bu dosyayı repoya geri yazar; böylece
hangi ilanların incelendiği, hangi bildirimlerin gönderildiği ve kaynakların
sağlığı saatten saate hatırlanır.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta

SURUM = 1


def _default() -> dict:
    return {
        "surum": SURUM,
        "kuruldu": None,
        "goruldu": {},
        "hatali_belge": {},
        "kaynak": {},
        "rg": {"bekleyen_gunler": [], "gun_durumu": {}, "son_tam_tarama": None, "son_anomali_uyarisi": None},
        "sayfa": {"son_tarama": None, "durum": {}, "temel_alinan": []},
        "giden_kutusu": [],
        "bildirilen": [],
        "gunluk": {"son_ozet": None, "sayac": {}},
        "telegram_chat_ids": [],
    }


class State:
    def __init__(self, path: str):
        self.path = path
        self.data = _default()
        self.load_error: str | None = None
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    loaded = json.load(f)
                base = _default()
                base.update(loaded)
                for k, v in _default().items():
                    if isinstance(v, dict):
                        merged = dict(v)
                        merged.update(base.get(k) or {})
                        base[k] = merged
                self.data = base
            except (OSError, ValueError) as e:
                # Bozuk dosyayı kaybetme: yedekle, sıfırdan başla
                os.replace(path, path + ".bozuk")
                self.load_error = str(e)
        self.dirty = False

    # ------------------------------------------------------------------ kayıt
    def save(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".durum-", suffix=".tmp", dir=os.path.dirname(os.path.abspath(self.path)))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.write("\n")
        os.replace(tmp, self.path)

    @property
    def initialized(self) -> bool:
        return bool(self.data.get("kuruldu"))

    # ------------------------------------------------------ görülen belgeler
    def is_seen(self, key: str) -> bool:
        return key in self.data["goruldu"]

    def mark_seen(self, key: str, status: str, source: str, now: datetime, extra: dict | None = None) -> None:
        rec = {"t": now.isoformat(timespec="minutes"), "s": status, "k": source}
        if extra:
            rec.update(extra)
        self.data["goruldu"][key] = rec
        self.data["hatali_belge"].pop(key, None)

    def doc_failed(self, key: str, err: str, now: datetime) -> int:
        rec = self.data["hatali_belge"].setdefault(key, {"n": 0})
        rec["n"] += 1
        rec["son"] = now.isoformat(timespec="minutes")
        rec["hata"] = err[:300]
        return rec["n"]

    # --------------------------------------------------------- kaynak sağlığı
    def source(self, name: str) -> dict:
        return self.data["kaynak"].setdefault(
            name, {"son_basari": None, "ardisik_hata": 0, "son_hata": "", "uyari_zamani": None, "hata_baslangic": None}
        )

    def source_ok(self, name: str, now: datetime) -> dict | None:
        """Başarıyı kaydeder; önceden uyarı gönderilmiş bir arızadan dönülüyorsa eski kaydı döndürür."""
        s = self.source(name)
        recovered = dict(s) if s.get("uyari_zamani") else None
        s.update({"son_basari": now.isoformat(timespec="minutes"), "ardisik_hata": 0, "son_hata": "",
                  "uyari_zamani": None, "hata_baslangic": None})
        return recovered

    def source_fail(self, name: str, err: str, now: datetime) -> int:
        s = self.source(name)
        s["ardisik_hata"] += 1
        s["son_hata"] = err[:300]
        if not s.get("hata_baslangic"):
            s["hata_baslangic"] = now.isoformat(timespec="minutes")
        return s["ardisik_hata"]

    def should_alert(self, name: str, now: datetime, every_hours: float = 12) -> bool:
        s = self.source(name)
        last = s.get("uyari_zamani")
        if last and now - datetime.fromisoformat(last) < timedelta(hours=every_hours):
            return False
        s["uyari_zamani"] = now.isoformat(timespec="minutes")
        return True

    # ------------------------------------------------------------ giden kutusu
    def outbox_add(self, msg: dict) -> None:
        if all(m.get("id") != msg.get("id") for m in self.data["giden_kutusu"]):
            self.data["giden_kutusu"].append(msg)

    # ----------------------------------------------------------- bildirilenler
    def recent_notified(self, inst_key: str | None, now: datetime, days: int = 5) -> dict | None:
        if not inst_key:
            return None
        for rec in reversed(self.data["bildirilen"]):
            if rec.get("kurum") == inst_key and now - datetime.fromisoformat(rec["t"]) < timedelta(days=days):
                return rec
        return None

    def add_notified(self, inst_key: str | None, key: str, source: str, level: str, now: datetime, name: str = "",
                     url: str = "", kadro: str = "", published: str = "", deadline: str = "") -> None:
        rec = {"kurum": inst_key, "ad": name, "anahtar": key, "kaynak": source, "seviye": level,
               "t": now.isoformat(timespec="minutes")}
        for k, v in (("url", url), ("kadro", kadro), ("ilan", published), ("son", deadline)):
            if v:
                rec[k] = v
        self.data["bildirilen"].append(rec)

    # --------------------------------------------------------------- sayaçlar
    def inc(self, name: str, n: int = 1) -> None:
        c = self.data["gunluk"]["sayac"]
        c[name] = c.get(name, 0) + n

    # --------------------------------------------------------------- temizlik
    def prune(self, now: datetime, keep_days: int = 200) -> None:
        cutoff = now - timedelta(days=keep_days)
        web_cutoff = now - timedelta(days=730)  # site bağlantıları eski ilanlar "yeni" sanılmasın diye uzun tutulur
        g = self.data["goruldu"]
        for k in [k for k, v in g.items() if _older(v.get("t"), web_cutoff if k.startswith("web:") else cutoff)]:
            del g[k]
        hb = self.data["hatali_belge"]
        for k in [k for k, v in hb.items() if _older(v.get("son"), now - timedelta(days=30))]:
            del hb[k]
        self.data["bildirilen"] = [r for r in self.data["bildirilen"] if not _older(r.get("t"), now - timedelta(days=90))]
        gd = self.data["rg"]["gun_durumu"]
        for k in sorted(gd)[:-60]:
            del gd[k]
        self.data["giden_kutusu"] = self.data["giden_kutusu"][-200:]


def _older(ts: str | None, cutoff: datetime) -> bool:
    if not ts:
        return False
    try:
        return datetime.fromisoformat(ts) < cutoff
    except ValueError:
        return False
