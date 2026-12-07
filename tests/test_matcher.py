from datetime import date

from vetpato.matcher import (
    KESIN,
    MYO,
    OLASI,
    classify,
    estimate_deadline,
    institution_key,
    institution_name,
    strip_boilerplate,
)
from vetpato.text import fold

# Resmî Gazete 13.10.2025 Ankara Üniversitesi ilanından (PDF metin çıkarımı biçiminde) kesit
ANKARA_RG = """Ankara Üniversitesi Rektörlüğünden:
Hindoloji AD Araş.Gör. 1 5 75/SAY 70
Hindoloji Anabilim Dalında tezli yüksek lisans
yapmış olmak ve Hindoloji Anabilim Dalında
doktora yapıyor olmak.
https://www.dtcf.ankara.edu.tr/
Genel Türk Tarihi AD Araş.Gör. 1 5 75/SAY 70 Genel Türk Tarihi Anabilim Dalında tezli
yüksek lisans veya doktora yapıyor olmak. https://www.dtcf.ankara.edu.tr/
VETERİNER
FAKÜLTESİ
Veterinerlik Patolojisi AD Araş.Gör. 1 4 75/SAY 70 Veteriner Fakültesi mezunu olmak. Patoloji
Anabilim Dalında doktora yapıyor olmak.
https://www.veterinary.ankara.ed
u.tr/
BİLİŞİM
TEKNOLOJİLERİ
MESLEK
YÜKSEKOKULU
13/10/2025 PAZARTESİ AHMET
ÇEŞİTLİ
10763
EBYS
"""

MUAFIYET = (
    "MUAFİYET: Tıpta, diş hekimliğinde, veteriner hekimlikte ve eczacılıkta uzmanlık eğitimini "
    "tamamlamış olanlar ile ... ALES şartından muaftır."
)


def test_ankara_real_ilan_is_kesin():
    r = classify(ANKARA_RG)
    assert r.level == KESIN
    assert any("Veterinerlik Patolojisi" in h.snippet for h in r.hits)
    assert "Araştırma Görevlisi" in r.titles


def test_tibbi_patoloji_with_muafiyet_is_ignored():
    text = (
        "Kütahya Sağlık Bilimleri Üniversitesi Rektörlüğünden:\n"
        "Tıp Fakültesi Temel Tıp Bilimleri Tıbbi Patoloji Dr. Öğr. Üyesi 1 Tıbbi Patoloji uzmanı olmak.\n"
        + "\n" * 8
        + MUAFIYET
    )
    assert classify(text).level is None


def test_medical_plain_patoloji_with_only_boilerplate_vet_is_ignored():
    text = "Tıp Fakültesi Patoloji Anabilim Dalı Doçent 1\n" + MUAFIYET
    assert classify(text).level is None


def test_muafiyet_list_form_is_stripped():
    s = fold("Tıp, Diş Hekimliği, Veteriner ve Eczacılık Fakültesi mezunlarından ALES şartı aranmaz.")
    assert "veteriner" not in strip_boilerplate(s)


def test_genuine_vet_requirement_not_stripped():
    s = fold("Veteriner Fakültesi mezunu olup Veteriner Patoloji alanında uzmanlaşmış olmak, ALES şartı aranmaz.")
    assert "veteriner" in strip_boilerplate(s)


def test_fitopatoloji_and_vet_anatomy_is_ignored():
    rows = [
        ["Ziraat Fakültesi", "Bitki Koruma", "Fitopatoloji", "Dr. Öğr. Üyesi", "1"],
        ["Veteriner Fakültesi", "Temel Bilimler", "Anatomi", "Arş. Gör.", "1"],
    ]
    text = "\n".join(" ".join(r) for r in rows)
    assert classify(text, rows).level is None


def test_section_header_row_gives_context():
    rows = [[], ["VETERİNER FAKÜLTESİ", "", "", ""], ["Klinik Öncesi Bilimler", "Patoloji", "Dr. Öğr. Üyesi", "1"]]
    r = classify("tablo", rows)
    assert r.level == KESIN
    assert r.hits[0].snippet.startswith("VETERİNER FAKÜLTESİ ›")
    assert "Dr. Öğretim Üyesi" in r.titles


def test_ocr_noise_is_tolerated():
    assert classify("Vetcriner Fakültesi Pato1oji Anabilim Dalı Arş. Gör. 1").level == KESIN
    assert classify("VETERİNER FAKÜLTESİ PATOLOJİ ANABİLİM DALI").level == KESIN


def test_letter_spaced_and_hyphenated():
    assert classify("V E T E R İ N E R  F A K Ü L T E S İ\nP A T O L O J İ  A B D").level == KESIN
    assert classify("Veteriner Fakültesi mezunu olup Pato-\nloji Anabilim Dalında doktora yapmış olmak").level == KESIN


def test_abbreviations_and_myo_and_english():
    assert classify("Vet. Fak. | Patoloji ABD | Arş.Gör. | 1").level == KESIN
    myo = (
        "Teknik Bilimler MYO Veterinerlik Bölümü Laborant ve Veteriner Sağlık Pr. Öğr. Gör. 1 "
        "Veteriner Fakültesi mezunu olup Veterinerlik Patolojisi alanında doktora yapmış olmak."
    )
    assert classify(myo).level == KESIN
    assert classify("Faculty of Veterinary Medicine | Department of Pathology | Research Assistant").level == KESIN


def test_far_apart_is_olasi():
    lines = ["Veteriner Fakültesi Temel Bilimler Anatomi Arş. Gör. 1 Veteriner Fakültesi mezunu olmak."]
    lines += [f"Mühendislik Fakültesi bölüm {i} Arş. Gör. 1" for i in range(20)]
    lines += ["Fen Fakültesi Biyoloji Bölümü Zooloji Dr. Öğr. Üyesi 1 Deneysel patoloji alanında çalışmaları olmak."]
    r = classify("\n".join(lines))
    assert r.level == OLASI
    assert any(h.snippet.startswith("Patoloji:") for h in r.hits)
    assert any(h.snippet.startswith("Veteriner:") for h in r.hits)
    assert classify("\n".join(lines), kesin_only=True).level is None


def test_myo_pathology_without_vet_word():
    myo = "Sağlık Hizmetleri Meslek Yüksekokulu Tıbbi Hizmetler ve Teknikler Patoloji Laboratuvar Teknikleri Pr. Öğr. Gör. 1 Patoloji alanında doktora yapmış olmak."
    r = classify(myo)
    assert r.level == MYO and "Öğretim Görevlisi" in r.titles
    medical = "Sağlık Hizmetleri MYO Patoloji Laboratuvar Teknikleri Öğr. Gör. 1 Tıp Fakültesi mezunu olup Tıbbi Patoloji uzmanı olmak."
    assert classify(medical).level is None
    assert classify(myo, myo=False).level is None
    assert classify(myo, kesin_only=True).level is None
    rows = [[], ["Sağlık Hizmetleri Meslek Yüksekokulu", "", ""], ["Patoloji Laboratuvar Teknikleri", "Öğr. Gör.", "Patoloji alanında yüksek lisans yapmış olmak."]]
    assert classify("x", rows).level == MYO
    vet_myo = "Gölhisar MYO Veterinerlik Bölümü Laborant ve Veteriner Sağlık Pr. Öğr. Gör. Veterinerlik Patolojisi alanında doktora"
    assert classify(vet_myo).level == KESIN


def test_non_vet_pathology_words_are_ignored():
    base = "Veteriner Fakültesi Anatomi Arş. Gör. 1\n" + "\n".join(["Fen Fakültesi Fizik"] * 10) + "\n"
    assert classify(base + "Felsefe Bölümü Ontoloji alanında çalışmaları olmak.").level is None
    assert classify(base + "Sağlık Bilimleri Fakültesi Dil ve Konuşma Patolojisi alanında doktora").level is None
    assert classify(base + "Tıp Fakültesi Tıbbi Patoloji Anabilim Dalı Doçent").level is None


def test_deadline_and_institution():
    pub = date(2026, 12, 7)
    d, est = estimate_deadline(fold("Başvurular ilanın Resmî Gazete'de yayımlandığı tarihten itibaren 15 (onbeş) gün içinde yapılır."), pub)
    assert (d, est) == (date(2026, 12, 21), False)
    d, est = estimate_deadline(fold("Son Başvuru Tarihi: 22.12.2026"), pub)
    assert (d, est) == (date(2026, 12, 22), False)
    d, est = estimate_deadline(fold("hiç tarih yok"), pub)
    assert (d, est) == (date(2026, 12, 21), True)
    t = "Burdur Mehmet Akif Ersoy Üniversitesi Rektörlüğünden:\nÜniversitemiz birimlerine..."
    assert institution_name(t) == "Burdur Mehmet Akif Ersoy Üniversitesi"
    assert institution_key(t) == "burdur mehmet akif ersoy universitesi"
    assert institution_key("Burdur Mehmet Akif Ersoy Üniversitesi Öğretim Elemanı Alım İlanı") == "burdur mehmet akif ersoy universitesi"


# --- Resmî Gazete Kasım 2026'dan gerçek ilan satırları (kısaltılmış) ---

def test_real_rg_rows_kesin():
    munzur = [[], ["2026/29", "Pertek Sakine Genç Meslek Yüksekokulu",
                   "Tıbbı Hizmetler ve Teknikler Bölümü Tıbbı Dokümantasyon ve Sekreterlik Pr.",
                   "Öğretim Görevlisi (Ders Verecek)", "1", "3",
                   "Veteriner Fakültesi lisans mezunu olmak, Veteriner Patoloji alanında tezli yüksek lisans yapmış olmak."]]
    r = classify("Munzur Üniversitesi Rektörlüğünden:", munzur)
    assert r.level == KESIN and "Öğretim Görevlisi" in r.titles
    ataturk = [[], ["61", "Veteriner Fakültesi", "Klinik Öncesi Bilimleri", "Veterinerlik Patolojisi", "Profesör", "1",
                    "Veteriner Fakültesi mezunu olmak. Veterinerlik Patolojisi Bilim alanında Doçent ünvanı almış olmak."]]
    assert classify("Atatürk Üniversitesi Rektörlüğünden:", ataturk).level == KESIN
    # MAKÜ ilanı taranmış PDF'ti; OCR çıktısı bozuk ama yakalanmalı
    maku_ocr = ("Bilimler ve Toksikolojisi Üyesi arı sağlığı konularında çalışmalar yapmış olmak. NN N\n"
                "Veterinerlik Patolojisi alanında doktora yapmış\n57 | Veteriner Fakültesi Klinik Öncesi Veterinerlik Patolojisi De Öğr.\n"
                "olmak; deneysel onkoloji modelleri konusunda Bilimler Üyesi")
    assert classify(maku_ocr).level == KESIN


def test_real_rg_biology_lab_programs_are_not_myo():
    rows = [[],
            ["Tıbbi Hizmetler ve Teknikler Bölümü Patoloji Laboratuvar Teknikleri Programı", "Dr. Öğr. Üyesi", "1",
             "Lisans ve yüksek lisans eğitimini biyoloji bölümünde tamamlamış olup, doktora çalışmasını kanser hücreleri üzerine yapmış olmak."],
            ["Öğr. Gör.", "Sağlık Hizmetleri Meslek Yüksekokulu", "Patoloji Laboratuvar Teknikleri", "1",
             "- Biyoloji alanında tezli yüksek lisans mezunu olmak, - Geçirimli ve taramalı elektron mikroskobu deneyimi."],
            ["3.", "Şuhut Sağlık Hizmetleri Meslek Yüksekokulu", "Tıbbi Hizmetler ve Teknikler Bölümü", "Patoloji Laboratuvar Teknikleri Pr.",
             "Öğretim Görevlisi (Ders Vermekle Görevli)", "Biyoloji lisans mezunu olmak. Biyoteknoloji alanında doktora yapmış olmak."]]
    text = "\n".join(" ".join(r) for r in rows if r) + "\nVeteriner Fakültesi Anatomi Arş. Gör."
    assert classify(text, rows).level is None


def test_real_rg_cukurova_medical_soft_tissue_is_not_olasi():
    text = "\n".join([
        "Çukurova Üniversitesi Rektörlüğünden:",
        "1 Ceyhan Veteriner Fakültesi Klinik Bilimler Veterinerlik Doğum ve Jinekolojisi Profesör 1 1",
        "Veterinerlik Doğum ve Jinekolojisi alanında doçent ünvanını almış olmak.",
        *[f"{i} Mühendislik Fakültesi İnşaat Mühendisliği Doçent 1 1" for i in range(2, 11)],
        "11 Tıp Fakültesi Cerrahi Tıp Bilimleri Tıbbi Patoloji Profesör 1 1",
        "Tıbbi patoloji alanında doçent ünvanı almış olmak,",
        "Kemik ve yumuşak doku patolojisi alanında deneyim sahibi olmak.",
        "12 Tıp Fakültesi Dahili Tıp Bilimleri Acil Tıp Profesör 1 1",
    ])
    assert classify(text).level is None


def test_real_pathology_row_comes_before_histopathology_mention():
    # MAKÜ 18.11.2026 ilanındaki gibi: histoloji kadrosunun şartında "histopatolojik" geçiyor
    rows = [
        [],
        ["21", "Veteriner Fakültesi", "Temel Bilimler", "Histoloji ve Embriyoloji", "Arş. Gör.", "1",
         "Histoloji ve Embriyoloji alanında doktora yapıyor olmak; histopatolojik hasar modelleri üzerine çalışmış olmak."],
        ["57", "Veteriner Fakültesi", "Klinik Öncesi Bilimler", "Veterinerlik Patolojisi", "Dr. Öğr. Üyesi", "1",
         "Veterinerlik Patolojisi alanında doktora yapmış olmak."],
    ]
    r = classify("Burdur Mehmet Akif Ersoy Üniversitesi Rektörlüğünden:", rows)
    assert r.level == KESIN
    assert "Veterinerlik Patolojisi" in r.hits[0].snippet
    assert r.titles == ["Dr. Öğretim Üyesi"]  # histoloji satırındaki Arş. Gör. karışmaz
    assert r.unit == "Veteriner Fakültesi — Veterinerlik Patolojisi"
