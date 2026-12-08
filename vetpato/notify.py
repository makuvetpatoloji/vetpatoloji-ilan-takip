"""Bildirim kanalları: Telegram (ana), ntfy ve e-posta (isteğe bağlı).

Gönderilemeyen mesajlar durum dosyasındaki "giden kutusu"nda bekler ve bir
sonraki çalıştırmada yeniden denenir; böylece Telegram anlık çökse bile
eşleşme bildirimi kaybolmaz.

Ortam değişkenleri (GitHub → Settings → Secrets and variables → Actions):
  TELEGRAM_BOT_TOKEN   @BotFather'dan alınan anahtar (zorunlu önerilir)
  TELEGRAM_CHAT_ID     İsteğe bağlı; yoksa bota yazdığın mesajdan otomatik bulunur
  NTFY_TOPIC           İsteğe bağlı ikinci kanal (ntfy uygulaması)
  EMAIL_TO, SMTP_USER, SMTP_PASS [, SMTP_HOST, SMTP_PORT]   İsteğe bağlı e-posta
  HEALTHCHECK_URL      İsteğe bağlı healthchecks.io adresi (sistem durursa haber verir)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta

import requests

from .messages import EMOJI, Message, esc

log = logging.getLogger(__name__)

PAROLA_ISTE = ("🔒 Bu bot parolayla çalışır. Bildirim almak için parolayı bu sohbete mesaj olarak yaz "
               "(grupta: /katil PAROLA). Parolayı botu kuran kişiden iste; yazdıysan parola yanlış olabilir.\n"
               "Not: bot mesajları yaklaşık 30 dakikada bir okur, cevap biraz gecikebilir.")

_RG_KEY = re.compile(r"^rg:(\d{4})(\d{2})(\d{2})-4-(\d+)")


def _rg_url(key: str) -> str:
    m = _RG_KEY.match(key or "")
    if not m:
        return ""
    y, mo, d, n = m.groups()
    return f"https://www.resmigazete.gov.tr/ilanlar/eskiilanlar/{y}/{mo}/{y}{mo}{d}-4-{n}.pdf"


def _rg_iso(key: str) -> str:
    m = _RG_KEY.match(key or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def _tr(iso: str) -> str:
    try:
        return date.fromisoformat(iso[:10]).strftime("%d.%m.%Y")
    except ValueError:
        return iso


def _keystream(token: str, n: int) -> bytes:
    out = b""
    i = 0
    while len(out) < n:
        out += hashlib.sha256(f"vetpato:{i}:{token}".encode()).digest()
        i += 1
    return out[:n]


def seal(text: str, token: str) -> str:
    """Sohbet kimliğini, yalnızca bot anahtarını bilen çözebilecek şekilde saklar (repo herkese açık)."""
    data = text.encode()
    return bytes(a ^ b for a, b in zip(data, _keystream(token, len(data)))).hex()


def unseal(hexdata: str, token: str) -> str:
    data = bytes.fromhex(hexdata)
    return bytes(a ^ b for a, b in zip(data, _keystream(token, len(data)))).decode("utf-8", "replace")


class Notifier:
    def __init__(self, state, *, dry_run: bool = False):
        self.state = state
        self.dry = dry_run
        self.dry_file = os.environ.get("VETPATO_DRYRUN_FILE")
        env = os.environ
        self.tg_token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
        self.tg_api = env.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
        self.tg_chats_env = [c.strip() for c in env.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
        self.ntfy_topic = env.get("NTFY_TOPIC", "").strip()
        self.ntfy_server = env.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
        self.ntfy_token = env.get("NTFY_TOKEN", "").strip()
        self.email_to = env.get("EMAIL_TO", "").strip()
        self.smtp_user = env.get("SMTP_USER", "").strip()
        self.smtp_pass = env.get("SMTP_PASS", "").strip()
        self.smtp_host = env.get("SMTP_HOST", "smtp.gmail.com").strip()
        self.smtp_port = int(env.get("SMTP_PORT", "465") or 465)
        self.healthcheck = env.get("HEALTHCHECK_URL", "").strip()
        self.session = requests.Session()
        self._tg_chats: list[str] | None = None
        self.sent = 0

    # ------------------------------------------------------------------ kanallar
    def channels(self) -> list[str]:
        ch = []
        if self.tg_token:
            ch.append("telegram")
        if self.ntfy_topic:
            ch.append("ntfy")
        if self.email_to and self.smtp_user and self.smtp_pass:
            ch.append("e-posta")
        return ch

    def telegram_chats(self) -> list[str]:
        """Bildirim gidecek Telegram sohbetleri (gerekirse bota gelen mesajları işleyerek)."""
        if self._tg_chats is None:
            if self.tg_chats_env or not self.tg_token:
                self._tg_chats = list(self.tg_chats_env)
            else:
                self.sync_telegram()
        return self._tg_chats or []

    # ---------------------------------------------------- alıcı listesi (parola)
    def _load_recipients(self) -> list[dict]:
        sealed = self.state.data.get("telegram_sohbet")
        if not sealed:
            return []
        try:
            raw = unseal(sealed, self.tg_token)
        except ValueError:
            return []
        if raw.startswith("["):
            try:
                return [r for r in json.loads(raw) if r.get("id")]
            except ValueError:
                return []
        return [{"id": c, "ad": ""} for c in raw.split(",") if c]

    def _save_recipients(self, recs: list[dict]) -> None:
        self.state.data["telegram_sohbet"] = seal(json.dumps(recs, ensure_ascii=False), self.tg_token)

    def _get_updates(self, offset: int | None) -> list[dict]:
        params = {"timeout": 0}
        if offset:
            params["offset"] = offset
        try:
            data = self.session.get(f"{self.tg_api}/bot{self.tg_token}/getUpdates", params=params, timeout=25).json()
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram getUpdates başarısız: %s", type(e).__name__)
            return []
        if not data.get("ok"):
            log.warning("Telegram getUpdates hatası: %s %s", data.get("error_code"), data.get("description"))
            return []
        return data.get("result") or []

    def _say(self, chat: str, html_text: str) -> None:
        self._telegram(chat, Message(id="tg", kind="bilgi", title="", html=html_text, text=html_text))

    def sync_telegram(self) -> None:
        """Bota gelen mesajları işler.

        - Parolayı (TELEGRAM_PAROLA) yazan sohbet alıcı listesine eklenir; liste boşsa ve
          parola tanımlı değilse ilk yazan sohbet (kurulum) eklenir.
        - /dur : o sohbet bildirim almayı bırakır.
        - /liste ve /cikar N : yalnızca ilk kaydolan sohbet (sahip) kullanabilir.
        - Kayıtlı olmayan bir sohbet parolasız yazarsa parola istenir (taramada bir kez).
        """
        from .text import fold_line

        recs = self._load_recipients()
        prev_last = int(self.state.data.get("telegram_son_guncelleme") or 0)
        last = prev_last
        pw = fold_line(os.environ.get("TELEGRAM_PAROLA", "")).strip()
        changed = False
        prompted: set[str] = set()
        updates = sorted(self._get_updates(prev_last + 1 if prev_last else None), key=lambda u: u.get("update_id", 0))
        for u in updates:
            uid = int(u.get("update_id", 0))
            if uid <= prev_last:
                continue
            last = max(last, uid)
            msg = u.get("message") or u.get("edited_message") or u.get("channel_post")
            if not msg:
                continue
            chat = msg.get("chat") or {}
            if chat.get("id") is None:
                continue
            cid = str(chat["id"])
            text = fold_line(msg.get("text") or "").strip()
            first = text.split()[0] if text else ""
            cmd = first.split("@")[0] if first.startswith("/") else ""
            name = chat.get("title") or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
            if chat.get("username"):
                name = f"{name} (@{chat['username']})".strip()
            ids = [r["id"] for r in recs]
            owner = ids[0] if ids else None

            if cmd in ("/dur", "/stop"):
                if cid in ids:
                    recs = [r for r in recs if r["id"] != cid]
                    changed = True
                    self._say(cid, "⏹ Bildirimler durduruldu. Yeniden başlatmak için parolayı yaz.")
                    if owner and owner != cid:
                        self._say(owner, f"👤 Bir alıcı listeden ayrıldı: {esc(name or cid)}")
                continue
            if cmd == "/liste" and cid == owner:
                lines = [f"{i}. {esc(r.get('ad') or '—')}" + (" (sen)" if i == 1 else "") for i, r in enumerate(recs, 1)]
                self._say(cid, "<b>Bildirim alanlar</b>\n" + "\n".join(lines) + "\n\nÇıkarmak için: /cikar SIRA_NO")
                continue
            if cmd == "/cikar" and cid == owner:
                parts = text.split()
                n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                if 2 <= n <= len(recs):
                    removed = recs.pop(n - 1)
                    changed = True
                    self._say(removed["id"], "Bu sohbet bildirim listesinden çıkarıldı.")
                    self._say(cid, f"✅ Çıkarıldı: {esc(removed.get('ad') or removed['id'])}")
                else:
                    self._say(cid, "Sıra numarası geçersiz. Listeyi görmek için /liste yaz.")
                continue
            if cid in ids:
                continue
            if pw and pw not in text:
                if cid not in prompted:
                    prompted.add(cid)
                    self._say(cid, PAROLA_ISTE)
                continue
            if pw or not recs:
                recs.append({"id": cid, "ad": name})
                changed = True
                log.info("Telegram alıcısı eklendi (%d kişi/grup).", len(recs))
                self._say(cid, "✅ Kaydedildi: veteriner patoloji ilan bildirimleri artık bu sohbete de gelecek.\n"
                               "Durdurmak için /dur yaz.")
                recent = self.recent_html()
                if recent:
                    self._say(cid, recent)
                if owner:
                    self._say(owner, f"👤 Yeni alıcı eklendi: <b>{esc(name or cid)}</b>\n"
                                     "Listeyi görmek için /liste, çıkarmak için /cikar SIRA_NO yaz.")
        if last != prev_last:
            self.state.data["telegram_son_guncelleme"] = last
        if changed:
            self._save_recipients(recs)
        if not recs:
            log.warning("Telegram alıcısı yok: botuna Telegram'dan mesaj yaz%s.", " (parolayla)" if pw else "")
        self._tg_chats = [r["id"] for r in recs]

    def recent_html(self, days: int = 30, limit: int = 8) -> str:
        """Son günlerde bildirilen ilanların kısa listesi (yeni katılanlar geçmişi görebilsin diye)."""
        now = datetime.now()
        seen = self.state.data.get("goruldu", {})
        lines: list[str] = []
        for r in reversed(self.state.data.get("bildirilen", [])):
            try:
                t = datetime.fromisoformat(r["t"]).replace(tzinfo=None)
            except (KeyError, ValueError):
                continue
            if now - t > timedelta(days=days):
                continue
            key = r.get("anahtar") or ""
            name = r.get("ad") or (seen.get(key) or {}).get("kurum") or (r.get("kurum") or "?").title()
            url = r.get("url") or _rg_url(key)
            pub = r.get("ilan") or _rg_iso(key)
            parts = [f"{EMOJI.get(r.get('seviye'), '•')} <b>{esc(name)}</b>"]
            if r.get("kadro"):
                parts.append(esc(r["kadro"]))
            if pub:
                parts.append(f"ilan {_tr(pub)}")
            son = r.get("son") or ""
            if son:
                gecti = son.rstrip("~")[:10] < date.today().isoformat()
                parts.append(f"son başvuru {_tr(son.rstrip('~'))}" + (" (tahmini)" if son.endswith("~") else "")
                             + (" — süresi doldu" if gecti else ""))
            line = " — ".join(parts)
            if url:
                line += f' — <a href="{esc(url)}">İlanı aç</a>'
            lines.append(line)
            if len(lines) >= limit:
                break
        if not lines:
            return f"📋 Son {days} günde bulunmuş veteriner patoloji ilanı yok. Yeni ilanlar buraya gelecek."
        return (f"📋 <b>Son {days} günde bulunan veteriner patoloji ilanları</b>\n" + "\n".join(lines)
                + "\n\nBundan sonraki ilanlar buraya otomatik gelecek.")

    def bot_info(self) -> tuple[bool, str]:
        """(token geçerli mi, bot kullanıcı adı ya da hata açıklaması)"""
        try:
            data = self.session.get(f"{self.tg_api}/bot{self.tg_token}/getMe", timeout=20).json()
        except Exception as e:  # noqa: BLE001
            return False, f"Telegram'a bağlanılamadı ({type(e).__name__})"
        if data.get("ok"):
            return True, "@" + str((data.get("result") or {}).get("username", "?"))
        return False, f"{data.get('error_code')} {data.get('description')}"

    def discover_chats(self) -> list[str]:
        try:
            r = self.session.get(f"{self.tg_api}/bot{self.tg_token}/getUpdates", timeout=20)
            data = r.json()
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram getUpdates başarısız: %s", type(e).__name__)
            return []
        if not data.get("ok"):
            log.warning("Telegram getUpdates hatası: %s %s", data.get("error_code"), data.get("description"))
            return []
        ids: list[str] = []
        for u in data.get("result", []) or []:
            for k in ("message", "edited_message", "channel_post", "my_chat_member"):
                chat = ((u.get(k) or {}).get("chat")) or {}
                cid = chat.get("id")
                if cid is not None and str(cid) not in ids:
                    ids.append(str(cid))
        return ids

    # -------------------------------------------------------------------- gönder
    def send(self, msg: Message) -> bool:
        if self.dry:
            out = f"\n===== [{msg.kind}] {msg.title}\n{msg.text}\n"
            print(out)
            if self.dry_file:
                with open(self.dry_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps(msg.to_dict(), ensure_ascii=False) + "\n")
            return True
        ok = False
        if self.tg_token:
            for chat in self.telegram_chats():
                ok = self._telegram(chat, msg) or ok
        if self.ntfy_topic:
            ok = self._ntfy(msg) or ok
        if self.email_to and self.smtp_user and self.smtp_pass and msg.kind not in ("ozet", "teyit"):
            ok = self._email(msg) or ok
        if ok:
            self.sent += 1
        return ok

    def send_owner(self, msg: Message) -> bool:
        """Yalnızca ilk kayıtlı Telegram sohbetine (sahip) gönderir; Telegram yoksa diğer kanallara."""
        if self.dry:
            return self.send(msg)
        chats = self.telegram_chats() if self.tg_token else []
        if chats:
            return self._telegram(chats[0], msg)
        return self.send(msg)

    def _telegram(self, chat: str, msg: Message) -> bool:
        url = f"{self.tg_api}/bot{self.tg_token}/sendMessage"
        payload = {"chat_id": chat, "text": msg.html, "parse_mode": "HTML", "disable_web_page_preview": True,
                   "disable_notification": bool(msg.silent)}
        for _ in range(4):
            try:
                r = self.session.post(url, json=payload, timeout=25)
            except requests.RequestException as e:
                log.warning("Telegram bağlantı hatası: %s", type(e).__name__)
                time.sleep(3)
                continue
            if r.status_code == 200:
                return True
            if r.status_code == 429:
                try:
                    wait = int(r.json().get("parameters", {}).get("retry_after", 5))
                except ValueError:
                    wait = 5
                time.sleep(min(wait, 30))
                continue
            if r.status_code == 400 and "parse" in r.text.lower() and "parse_mode" in payload:
                payload = {"chat_id": chat, "text": msg.text[:4000], "disable_web_page_preview": True,
                           "disable_notification": bool(msg.silent)}
                continue
            log.error("Telegram mesajı gönderilemedi: HTTP %s %s", r.status_code, r.text[:200])
            return False
        return False

    def _ntfy(self, msg: Message) -> bool:
        pr = {"high": 5, "normal": 3, "low": 2}.get(msg.priority, 3)
        if msg.silent:
            pr = 1
        payload = {"topic": self.ntfy_topic, "title": msg.title[:200], "message": msg.text[:3800], "priority": pr,
                   "tags": [{"eslesme": "rotating_light", "uyari": "warning", "ozet": "white_check_mark"}.get(msg.kind, "bell")]}
        if msg.url:
            payload["click"] = msg.url
        headers = {"Authorization": f"Bearer {self.ntfy_token}"} if self.ntfy_token else {}
        try:
            r = self.session.post(self.ntfy_server, json=payload, headers=headers, timeout=25)
            if r.status_code < 300:
                return True
            log.error("ntfy gönderilemedi: HTTP %s", r.status_code)
        except requests.RequestException as e:
            log.warning("ntfy bağlantı hatası: %s", type(e).__name__)
        return False

    def _email(self, msg: Message) -> bool:
        import smtplib
        from email.header import Header
        from email.mime.text import MIMEText

        m = MIMEText(msg.text + "\n", "plain", "utf-8")
        m["Subject"] = Header(msg.title, "utf-8")
        m["From"] = self.smtp_user
        m["To"] = self.email_to
        try:
            if self.smtp_port == 465:
                with smtplib.SMTP_SSL(self.smtp_host, self.smtp_port, timeout=30) as s:
                    s.login(self.smtp_user, self.smtp_pass)
                    s.sendmail(self.smtp_user, [x.strip() for x in self.email_to.split(",")], m.as_string())
            else:
                with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=30) as s:
                    s.starttls()
                    s.login(self.smtp_user, self.smtp_pass)
                    s.sendmail(self.smtp_user, [x.strip() for x in self.email_to.split(",")], m.as_string())
            return True
        except Exception as e:  # noqa: BLE001
            log.error("E-posta gönderilemedi: %s", type(e).__name__)
            return False

    # -------------------------------------------------------------- giden kutusu
    def queue(self, msg: Message) -> None:
        self.state.outbox_add(msg.to_dict())

    def flush(self) -> tuple[int, int]:
        """Giden kutusundaki mesajları gönderir: (gönderilen, bekleyen)."""
        box = self.state.data["giden_kutusu"]
        if not box:
            return 0, 0
        if not self.dry and not self.channels():
            log.warning("Hiçbir bildirim kanalı tanımlı değil; %d mesaj giden kutusunda bekliyor.", len(box))
            return 0, len(box)
        remaining = []
        sent = 0
        now = datetime.now()
        for d in box:
            m = Message.from_dict(d)
            try:
                age = now - datetime.fromisoformat(m.created)
            except (TypeError, ValueError):
                age = timedelta(0)
            if m.kind in ("ozet", "teyit") and age > timedelta(hours=48):
                continue  # eskimiş özetleri biriktirme
            if self.send(m):
                sent += 1
            else:
                remaining.append(d)
        self.state.data["giden_kutusu"] = remaining
        return sent, len(remaining)

    # ----------------------------------------------------------- canlılık sinyali
    def ping(self, ok: bool, note: str = "") -> None:
        if not self.healthcheck or self.dry:
            return
        url = self.healthcheck.rstrip("/") + ("" if ok else "/fail")
        try:
            self.session.post(url, data=note.encode("utf-8")[:10000], timeout=15)
        except requests.RequestException:
            log.warning("healthchecks sinyali gönderilemedi")
