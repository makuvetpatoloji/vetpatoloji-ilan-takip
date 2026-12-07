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
import time
from datetime import datetime, timedelta

import requests

from .messages import Message

log = logging.getLogger(__name__)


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
        if self._tg_chats is not None:
            return self._tg_chats
        chats = list(self.tg_chats_env)
        if not chats and self.tg_token:
            sealed = self.state.data.get("telegram_sohbet")
            if sealed:
                try:
                    chats = [c for c in unseal(sealed, self.tg_token).split(",") if c]
                except ValueError:
                    chats = []
            found = self.discover_chats()
            new = [c for c in found if c not in chats]
            if new:
                chats += new
                self.state.data["telegram_sohbet"] = seal(",".join(chats), self.tg_token)
                log.info("Telegram sohbeti bulundu ve kaydedildi (%d).", len(chats))
            if not chats:
                log.warning("Telegram sohbet kimliği yok: botuna Telegram'dan bir mesaj (ör. 'merhaba') yaz.")
        self._tg_chats = chats
        return chats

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
