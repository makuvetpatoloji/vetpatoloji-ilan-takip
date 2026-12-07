"""`analiz --ornek-gonder`: eşleşen ilanı ÖRNEK etiketiyle yalnızca sahibe gönderir."""

from fixtures import MED_FACULTY, VET_FACULTY, rg_ilan_pdf

from vetpato import cli
from vetpato.notify import Notifier, seal
from vetpato.state import State


def test_sample_goes_only_to_owner_with_new_format(tmp_path, monkeypatch):
    pdf = tmp_path / "20261116-4-5.pdf"
    pdf.write_bytes(rg_ilan_pdf("Atatürk Üniversitesi", [MED_FACULTY, VET_FACULTY]))
    state_path = tmp_path / "durum.json"
    st = State(str(state_path))
    st.data["telegram_sohbet"] = seal('[{"id": "111", "ad": "Burak"}, {"id": "222", "ad": "Ali"}]', "TOKEN")
    st.save()

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TOKEN")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_PAROLA", raising=False)
    monkeypatch.setenv("VETPATO_STATE", str(state_path))
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(Notifier, "_get_updates", lambda self, offset: [])
    monkeypatch.setattr(Notifier, "_telegram", lambda self, chat, msg: sent.append((chat, msg.html)) or True)

    assert cli.main(["analiz", "--ornek-gonder", str(pdf)]) == 0
    assert [c for c, _ in sent] == ["111"]  # yalnızca sahip
    html = sent[0][1]
    assert html.startswith("🧪 <b>ÖRNEK BİLDİRİM</b>")
    assert "🏛 <b>Atatürk Üniversitesi</b>" in html
    assert "Kadro: <b>Dr. Öğretim Üyesi (öğretim üyesi)</b>" in html
    assert "İlan tarihi: <b>16.11.2026</b> (Resmî Gazete)" in html
    assert "Son başvuru" in html
    assert "🔎" not in html and "immünohistokimya" not in html  # eşleşen satır metni bildirime yazılmaz


def test_no_match_sends_nothing(tmp_path, monkeypatch):
    pdf = tmp_path / "ilan.pdf"
    pdf.write_bytes(rg_ilan_pdf("Kütahya Sağlık Bilimleri Üniversitesi", [MED_FACULTY]))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    monkeypatch.setenv("VETPATO_STATE", str(tmp_path / "durum.json"))
    sent = []
    monkeypatch.setattr(Notifier, "_telegram", lambda self, chat, msg: sent.append(chat) or True)
    assert cli.main(["analiz", "--ornek-gonder", str(pdf)]) == 1
    assert sent == []
