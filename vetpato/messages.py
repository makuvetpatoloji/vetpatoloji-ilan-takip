"""Bildirim metinleri (Telegram HTML + düz metin)."""

from __future__ import annotations

import html
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime

from .matcher import KESIN, MYO, OGRETIM_ELEMANI, OGRETIM_UYESI, OLASI, Result

TG_LIMIT = 3900


@dataclass
class Message:
    id: str
    kind: str  # eslesme | teyit | okunamadi | uyari | iyilesme | ozet | kurulum | test
    title: str
    html: str
    text: str
    url: str | None = None
    priority: str = "normal"  # high | normal | low
    silent: bool = False
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="minutes"))

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Message":
        return Message(**{k: d.get(k) for k in Message.__dataclass_fields__ if k in d})


def esc(s: str | None) -> str:
    return html.escape(s or "", quote=False)


def _fit(parts_html: list[str], parts_text: list[str]) -> tuple[str, str]:
    h = "\n".join(parts_html)
    while len(h) > TG_LIMIT and len(parts_html) > 3:
        parts_html.pop(-2)
        h = "\n".join(parts_html)
    if len(h) > TG_LIMIT:
        h = h[: TG_LIMIT - 1] + "…"
    return h, "\n".join(parts_text)


def _d(x: date | None) -> str:
    return x.strftime("%d.%m.%Y") if x else ""


EMOJI = {KESIN: "🚨", MYO: "🟣", OLASI: "⚠️"}
HEADS = {
    KESIN: "🚨 VETERİNER PATOLOJİ İLANI",
    MYO: "🟣 MYO PATOLOJİ KADROSU",
    OLASI: "⚠️ OLASI veteriner patoloji ilanı",
}
NOTES = {
    MYO: "ℹ️ Meslek yüksekokulunda patoloji kadrosu; 'veteriner' şartı yazmıyor. Başvuru koşullarını kontrol et.",
    OLASI: "ℹ️ Belgede hem 'veteriner' hem 'patoloji' geçiyor ama aynı satırda değil. İlanı açıp kontrol et.",
}


def kadro_label(titles: list[str]) -> str:
    uye = [t for t in titles if t in OGRETIM_UYESI]
    elem = [t for t in titles if t in OGRETIM_ELEMANI]
    parts = []
    if uye:
        parts.append(", ".join(uye) + " (öğretim üyesi)")
    if elem:
        parts.append(", ".join(elem) + " (öğretim elemanı)")
    return " + ".join(parts)


def match_message(*, key: str, source: str, url: str, result: Result, institution: str | None,
                  published: date | None, deadline: date | None, deadline_estimated: bool,
                  duplicate_of: str | None = None, title: str = "", expired: bool = False) -> Message:
    head = HEADS.get(result.level or OLASI, HEADS[OLASI])
    if duplicate_of:
        head = f"🔁 Teyit ({source}): {head[2:].strip()}"
    elif expired:
        head = f"📦 Süresi dolmuş: {head[2:].strip()}"
    inst = institution or title or ""
    ph = [f"<b>{esc(head)}</b>"]
    pt = [head]
    if inst:
        ph.append(f"🏛 <b>{esc(inst)}</b>")
        pt.append(f"Kurum: {inst}")
    if result.unit:
        ph.append(f"🏫 {esc(result.unit)}")
        pt.append(f"Birim: {result.unit}")
    kadro = kadro_label(result.titles) or "belirlenemedi, ilanı kontrol et"
    ph.append(f"📌 Kadro: <b>{esc(kadro)}</b>")
    pt.append(f"Kadro: {kadro}")
    if published:
        ph.append(f"📅 İlan tarihi: <b>{_d(published)}</b> ({esc(source)})")
        pt.append(f"İlan tarihi: {_d(published)} ({source})")
    else:
        today = date.today()
        ph.append(f"📅 Görüldüğü tarih: {_d(today)} ({esc(source)})")
        pt.append(f"Görüldüğü tarih: {_d(today)} ({source})")
    if deadline:
        dl = _d(deadline) + (" (tahmini)" if deadline_estimated else "")
        ph.append(f"⏳ Son başvuru: <b>{esc(dl)}</b>")
        pt.append(f"Son başvuru: {dl}")
    for h in result.hits[:4]:
        ph.append(f"🔎 <i>{esc(h.snippet[:420])}</i>")
        pt.append(f"» {h.snippet[:420]}")
    if result.level in NOTES:
        ph.append(NOTES[result.level])
        pt.append(NOTES[result.level])
    if duplicate_of:
        ph.append("Bu ilan için daha önce bildirim gitti; başka kaynakta da görüldü.")
    ph.append(f'🔗 <a href="{esc(url)}">İlanı aç</a>')
    pt.append(url)
    h, t = _fit(ph, pt)
    title_line = f"{head} — {inst}" if inst else head
    quiet = bool(duplicate_of) or expired
    return Message(id=f"m:{key}", kind="teyit" if duplicate_of else "eslesme", title=title_line[:180], html=h, text=t,
                   url=url, priority="low" if quiet else "high", silent=quiet)


def sample_of(msg: Message) -> Message:
    """Eski bir ilandan üretilen bildirimi açıkça ÖRNEK olarak işaretler."""
    note = "🧪 <b>ÖRNEK BİLDİRİM</b> — yeni ilan değil; bildirim biçimini göstermek için eski bir ilandan üretildi."
    return replace(msg, id="ornek:" + msg.id, kind="ornek", title=("ÖRNEK — " + msg.title)[:180],
                   html=note + "\n\n" + msg.html, text="ÖRNEK BİLDİRİM (eski ilan)\n\n" + msg.text,
                   priority="low", silent=True)


def unreadable_message(*, key: str, source: str, url: str, title: str, reason: str) -> Message:
    head = "📄 Okunamayan ilan belgesi — elle kontrol et"
    body = [f"<b>{esc(head)}</b>", f"📄 Kaynak: {esc(source)}"]
    if title:
        body.append(f"📝 {esc(title[:200])}")
    body += [f"❗ {esc(reason[:300])}", "Belge birkaç denemede okunamadı; içinde veteriner patoloji kadrosu olup olmadığını sistem doğrulayamadı.",
             f'🔗 <a href="{esc(url)}">Belgeyi aç</a>']
    text = "\n".join([head, f"Kaynak: {source}", title, reason, url])
    return Message(id=f"o:{key}", kind="okunamadi", title=head, html="\n".join(body), text=text, url=url)


def source_alert(*, name: str, failures: int, error: str, since: str | None) -> Message:
    head = f"🔴 Kaynak okunamıyor: {name}"
    since_txt = f" ({_fmt_ts(since)} itibarıyla)" if since else ""
    body = [f"<b>{esc(head)}</b>", f"Art arda {failures} denemedir okunamadı{esc(since_txt)}.", f"Son hata: <code>{esc(error[:300])}</code>",
            "Sistem denemeye devam ediyor; düzelince haber vereceğim. Diğer kaynaklar çalışmaya devam ediyor."]
    text = "\n".join([head, f"Art arda {failures} denemedir okunamadı{since_txt}.", f"Son hata: {error[:300]}"])
    return Message(id=f"u:{name}:{since}", kind="uyari", title=head, html="\n".join(body), text=text, priority="high")


def source_recovered(*, name: str, since: str | None) -> Message:
    head = f"🟢 {name} yeniden okunuyor"
    extra = f"Arıza başlangıcı: {_fmt_ts(since)}." if since else ""
    body = [f"<b>{esc(head)}</b>", esc(extra), "Arıza süresince yayımlanan ilanlar da geriye dönük tarandı."]
    return Message(id=f"i:{name}:{since}", kind="iyilesme", title=head, html="\n".join(x for x in body if x),
                   text=f"{head}\n{extra}", priority="normal")


def anomaly_alert(*, key: str, text: str) -> Message:
    head = "🟠 Olağandışı durum"
    return Message(id=f"a:{key}", kind="uyari", title=head, html=f"<b>{head}</b>\n{esc(text)}", text=f"{head}\n{text}",
                   priority="high")


def daily_summary(*, day: date, counters: dict, health: list[str], sites: dict | None, recent: list[str],
                  silent: bool) -> Message:
    c = counters
    head = f"✅ Günlük durum — {_d(day)}: sistem çalışıyor"
    lines = [
        f"Tarama sayısı: {c.get('calisma', 0)}",
        f"Resmî Gazete: {c.get('rg_belge', 0)} ilan belgesi incelendi ({c.get('rg_akademik', 0)} akademik)",
        f"memurlar.net: {c.get('memurlar', 0)} ilan incelendi ({c.get('ocr_gorsel', 0)} görsel OCR)",
    ]
    if sites:
        lines.append(f"Üniversite siteleri: {sites.get('erisilen', 0)}/{sites.get('toplam', 0)} erişilebilir, "
                     f"{c.get('site_belge', 0)} yeni duyuru incelendi")
    found = c.get("eslesme", 0)
    lines.append(f"Bulunan veteriner patoloji ilanı: {found}" + (" (bildirildi)" if found else ""))
    if recent:
        lines.append("Son 30 günde bildirilenler: " + "; ".join(recent[:5]))
    if health:
        lines.append("⚠️ Dikkat: " + " | ".join(health[:6]))
    h = f"<b>{esc(head)}</b>\n" + "\n".join(esc(l) for l in lines)
    return Message(id=f"g:{day.isoformat()}", kind="ozet", title=head, html=h, text=head + "\n" + "\n".join(lines),
                   priority="low", silent=silent)


def setup_summary(*, days: int, found: list[dict], counters: dict, sites: dict | None, institutions: int) -> Message:
    head = "🎉 Veteriner patoloji ilan takibi kuruldu ve çalışıyor"
    lines = [
        f"Resmî Gazete'nin son {days} günü tarandı: {counters.get('rg_belge', 0)} ilan belgesi "
        f"({counters.get('rg_akademik', 0)} akademik ilan) incelendi.",
        f"memurlar.net: {counters.get('memurlar', 0)} ilan incelendi.",
        f"Toplam {institutions} farklı kurumun akademik ilanı okundu.",
    ]
    if sites:
        lines.append(f"Üniversite siteleri: {sites.get('erisilen', 0)}/{sites.get('toplam', 0)} siteye erişildi; "
                     "mevcut duyurular temel alındı, bundan sonra yeni çıkanlar izlenecek.")
    if found:
        lines.append(f"Son {days} günde bulunan veteriner patoloji ilanları ({len(found)}):")
        for f in found[:10]:
            kadro = f" — {f['kadro']}" if f.get("kadro") else ""
            lines.append(f"{EMOJI.get(f['seviye'], '•')} {f['kurum']}{kadro} — {f['tarih']} — {f['url']}")
    else:
        lines.append(f"Son {days} günde veteriner patoloji ilanı çıkmamış.")
    lines.append("Bundan sonra her saat taranacak; ilan çıkınca anında mesaj gelecek. Her sabah kısa bir 'sistem çalışıyor' özeti gelecek.")
    h = f"<b>{esc(head)}</b>\n" + "\n".join(esc(l) for l in lines)
    h, t = _fit(h.split("\n"), [head] + lines)
    return Message(id="kurulum", kind="kurulum", title=head, html=h, text=t, priority="normal")


def test_message() -> Message:
    head = "✅ Test bildirimi"
    body = "Bu mesajı aldıysan veteriner patoloji ilan takibinin bildirimleri çalışıyor."
    return Message(id=f"t:{datetime.now().isoformat(timespec='seconds')}", kind="test", title=head,
                   html=f"<b>{head}</b>\n{body}", text=f"{head}\n{body}")


def _fmt_ts(ts: str | None) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromisoformat(ts).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return ts
