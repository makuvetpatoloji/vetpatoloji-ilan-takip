"""Telegram alıcı listesi: parola ile katılma, /dur, /liste, /cikar."""

from vetpato.notify import Notifier, unseal
from vetpato.state import State


class FakeTG(Notifier):
    def __init__(self, state, updates):
        super().__init__(state)
        self.queue_updates = updates
        self.said: list[tuple[str, str]] = []

    def _get_updates(self, offset):
        out = [u for u in self.queue_updates if not offset or u["update_id"] >= offset]
        return out

    def _telegram(self, chat, msg):
        self.said.append((chat, msg.html))
        return True


def upd(uid, chat_id, text, **chat):
    return {"update_id": uid, "message": {"chat": {"id": chat_id, **chat}, "text": text}}


def make(tmp_path, monkeypatch, updates, parola="Vet-Pato 2026"):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TOKEN")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    if parola:
        monkeypatch.setenv("TELEGRAM_PAROLA", parola)
    else:
        monkeypatch.delenv("TELEGRAM_PAROLA", raising=False)
    st = State(str(tmp_path / "durum.json"))
    return st, FakeTG(st, updates)


def test_password_flow(tmp_path, monkeypatch):
    st, n = make(tmp_path, monkeypatch, [])
    # Önceden kayıtlı sahip (eski biçim: virgüllü kimlik listesi)
    from vetpato.notify import seal

    st.data["telegram_sohbet"] = seal("111", "TOKEN")
    n.queue_updates = [
        upd(1, 111, "merhaba", first_name="Burak"),
        upd(2, 222, "merhaba", first_name="Yabancı"),  # parola yok: eklenmez
        upd(3, 333, "selam VET-PATO 2026", first_name="Ali", username="ali"),  # parola (büyük/küçük harf farkı önemsiz)
        upd(4, -999, "/start@vetpato_ilan_burak_bot vet-pato 2026", title="Patoloji Grubu"),  # grup
    ]
    assert n.telegram_chats() == ["111", "333", "-999"]
    said = dict()
    for chat, text in n.said:
        said.setdefault(chat, []).append(text)
    assert "222" not in said
    assert any("Kaydedildi" in t for t in said["333"]) and any("Kaydedildi" in t for t in said["-999"])
    assert sum("Yeni alıcı" in t for t in said["111"]) == 2
    assert st.data["telegram_son_guncelleme"] == 4
    assert "333" not in json_dump(st)  # kimlikler şifreli

    # Aynı güncellemeler tekrar gelse de ikinci kez işlenmez
    n2 = FakeTG(st, n.queue_updates + [upd(5, 111, "/liste"), upd(6, 111, "/cikar 2"), upd(7, -999, "/dur@vetpato_ilan_burak_bot")])
    assert n2.telegram_chats() == ["111"]
    texts = [t for c, t in n2.said]
    assert any("Bildirim alanlar" in t and "Ali (@ali)" in t for t in texts)
    assert any("Çıkarıldı: Ali" in t for t in texts)
    assert any(c == "-999" and "durduruldu" in t for c, t in n2.said)
    assert not any("Kaydedildi" in t for t in texts)


def test_password_required_even_for_first_and_owner_rules(tmp_path, monkeypatch):
    st, n = make(tmp_path, monkeypatch, [upd(1, 111, "merhaba"), upd(2, 333, "vet-pato 2026"), upd(3, 333, "/cikar 1"), upd(4, 333, "/liste")],
                 parola="vet-pato 2026")
    # parola tanımlıyken liste boşsa bile parolasız katılım yok
    assert n.telegram_chats() == ["333"]
    st2, n2 = make(tmp_path / "b", monkeypatch, [upd(1, 111, "merhaba"), upd(2, 222, "merhaba"), upd(3, 333, "/cikar 1")], parola="")
    (tmp_path / "b").mkdir(exist_ok=True)
    assert n2.telegram_chats() == ["111"]  # parola yokken yalnızca ilk kurulum sohbeti eklenir


def json_dump(st):
    import json

    return json.dumps(st.data)


def test_sealed_roundtrip():
    from vetpato.notify import seal

    assert unseal(seal('[{"id": "1", "ad": "Ç"}]', "T"), "T") == '[{"id": "1", "ad": "Ç"}]'
