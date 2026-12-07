# Veteriner Patoloji İlan Takibi

Türkiye'deki üniversitelerin **veteriner patoloji** ile ilgili öğretim üyesi ve öğretim elemanı ilanlarını
**saatte iki kez** (her saatin 19. ve 49. dakikasında) tarar. İlan bulduğu anda **Telegram'a bildirim** gönderir. GitHub üzerinde çalıştığı için
bilgisayarın kapalıyken de devam eder.

## Nasıl çalışır?

Üç bağımsız kaynak birlikte taranır. Biri bozulsa diğerleri ilanı yakalar.

| Katman | Kaynak | Ne kapsar |
|---|---|---|
| **Ana** | Resmî Gazete — İlan Bölümü / Çeşitli İlânlar | Devlet ve vakıf üniversitelerinin **bütün** akademik ilanları burada yayımlanmak zorunda. Gazete her gece 00:00'da çıkar. Sistem o günün **her ilan PDF'ini** açıp satır satır okur. Belli bir üniversite listesine bakmadığı için hiçbir üniversite ya da MYO atlanmaz. |
| Yedek | memurlar.net — Akademik İlanlar (devlet + vakıf) | Gazete sitesine erişilemezse ya da sayfa yapısı değişirse devreye girer. Tablolar resim olarak yayımlandığı için OCR ile okunur. |
| Ek | 71 üniversitenin kendi sitesi | Veteriner fakültesi olan 30 üniversite ve "Laborant ve Veteriner Sağlık" MYO programı olan 41 üniversite. İlan sayfaları (Akademik İlanlar, Personel Daire Başkanlığı...) menülerden otomatik bulunur. Yeni ilan bağlantısı çıkınca açılıp okunur. |

### Bildirim türleri

| Mesaj | Anlamı |
|---|---|
| 🚨 **VETERİNER PATOLOJİ İLANI** | Aynı satırda "veteriner" ve "patoloji" geçiyor (ör. *Veteriner Fakültesi › Patoloji › Dr. Öğr. Üyesi*). Birleşik tablo hücreleri de çözülür. |
| 🟣 **MYO PATOLOJİ KADROSU** | Meslek yüksekokulunda "veteriner" yazmayan ama tıbbi de olmayan bir patoloji kadrosu (ör. "Patoloji alanında doktora yapmış olmak"). |
| ⚠️ **OLASI** | Aynı ilanda ikisi de geçiyor ama ayrı yerlerde. İlanı açıp kontrol et. |
| 🔁 Teyit | Bildirilmiş bir ilan başka bir kaynakta da görüldü. Sessiz gelir. |
| 📄 Okunamayan belge | Bir ilan belgesi birkaç denemede okunamadı. Elle kontrol etmen için bağlantısı gelir. |
| 🔴 / 🟢 | Bir kaynak art arda okunamıyor / tekrar okunuyor. |
| 🟠 Olağandışı durum | Örneğin Resmî Gazete'de günlerce hiç üniversite ilanı görünmedi (sayfa yapısı değişmiş olabilir). |
| ✅ Günlük durum | Her sabah 09:00'da sessiz özet gelir: sistem çalışıyor, ne kadar ilan incelendi, sorun var mı. **Bu mesaj gelmiyorsa sistem durmuş demektir.** |

Her ilan bildiriminde şunlar yazar:

```
🚨 VETERİNER PATOLOJİ İLANI
🏛 Atatürk Üniversitesi
🏫 Veteriner Fakültesi — Veterinerlik Patolojisi
📌 Kadro: Profesör (öğretim üyesi)
📅 İlan tarihi: 16.11.2026 (Resmî Gazete)
⏳ Son başvuru: 30.11.2026
🔗 İlanı aç
```

Kadro satırı ilandaki unvana göre *Profesör*, *Doçent*, *Dr. Öğretim Üyesi* (öğretim üyesi) ya da
*Öğretim Görevlisi*, *Araştırma Görevlisi* (öğretim elemanı) olur. Unvan çıkarılamazsa "belirlenemedi, ilanı kontrol et"
yazar. Son başvuru tarihi ilanda gün sayısı olarak verilmişse hesaplanır, kesin değilse "(tahmini)" eklenir.

Bildirim tetiklemeyenler: "Tıbbi patoloji", "fitopatoloji", "oral/dil-konuşma patolojisi" ve ilanların çoğunda
geçen *"tıpta, diş hekimliğinde, veteriner hekimlikte ve eczacılıkta uzmanlık…"* muafiyet cümlesi.

### Gerçek veriyle deneme (7 Aralık 2026)
Kurulumdan önce son 30 günün Resmî Gazete ilanları tarandı: 396 ilan belgesi, 114 kurumun 185 akademik ilanı okundu.
Bulunan veteriner patoloji ilanları:
- Munzur Üniversitesi, 10.11.2026: Pertek MYO Öğr. Gör., "Veteriner Patoloji alanında tezli YL" şartlı
- Atatürk Üniversitesi, 16.11.2026: Veterinerlik Patolojisi Profesör
- Burdur Mehmet Akif Ersoy Üniversitesi, 18.11.2026: Veterinerlik Patolojisi Dr. Öğr. Üyesi (taranmış PDF; OCR ile okundu)

Yanlış alarm çıkmadı. Biyoloji mezunu isteyen "Patoloji Laboratuvar Teknikleri" kadroları ve tıp fakültesi patoloji kadroları elendi.

### Kaçırmamak için alınan önlemler
- Her taramada son 3 gün yeniden kontrol edilir. GitHub birkaç saat çalışmasa bile aradaki günler sonradan taranır.
- Telegram o an çalışmıyorsa mesaj kaybolmaz; bekletilir ve bir sonraki taramada tekrar gönderilir.
- Okunamayan belge sessizce atlanmaz, sana bağlantısı gönderilir.
- Kaynak arızası, tarama hatası ve olağandışı durumlar için ayrıca uyarı gelir.
- İstersen healthchecks.io eklenebilir: GitHub tamamen durursa haber verir (aşağıda).

## Kurulum (5 dakika)

1. **Telegram botu oluştur:** Telegram'da **@BotFather**'a `/newbot` yaz, bota bir ad ver. Verdiği **token**'ı kopyala
   (`123456789:AA...` biçiminde). Sonra kendi botunu aç ve ona **"merhaba"** yaz. Bu adım önemli: bot seni böyle tanır.
2. **Token'ı GitHub'a ekle:** bu repoda **Settings → Secrets and variables → Actions → New repository secret**
   - Name: `TELEGRAM_BOT_TOKEN`
   - Secret: kopyaladığın token
3. **Dene:** **Actions** sekmesi → soldan **"Veteriner patoloji ilan taraması"** → **Run workflow** →
   işlem: `test-bildirim` → **Run workflow**. Bir dakika içinde Telegram'a "✅ Test bildirimi" gelmeli.

Kurulum bu kadar. Sistem saatte iki kez kendiliğinden çalışır. İlk tarama son 30 günü tarar ve
"🎉 kuruldu" özetini gönderir. Token eklenmeden önce oluşan mesajlar bekletilir, token eklenince gelir.

## Bildirimleri başkalarıyla paylaşmak (parola)

1. GitHub'da **Settings → Secrets and variables → Actions → New repository secret**: Name `TELEGRAM_PAROLA`, Secret: istediğin bir parola.
2. Eklemek istediğin kişi:
   - **Tek kişi:** Telegram'da botu açar, **Başlat**'a basar ve parolayı yazar.
   - **Grup:** botu gruba eklersin, gruptan biri `/start@BOT_ADIN PAROLA` yazar (bot adı `@` ile başlayan kullanıcı adıdır).
3. En geç yarım saat içinde "✅ Kaydedildi" mesajı gelir; sana da "👤 Yeni alıcı eklendi" bildirimi düşer.

Komutlar: `/dur` (o sohbet bildirim almayı bırakır). Yalnızca sen: `/liste` (alıcıları gösterir), `/cikar 2` (2. sıradakini çıkarır).
Parolayı bilmeyenler bota yazsa da eklenmez. Alıcı listesi durum dosyasında şifreli tutulur.

## Yedek zamanlayıcı (bir kez ayarlanır)

GitHub'ın kendi zamanlayıcısı yeni hesaplarda bazen hiç çalışmaz ya da saatlerce gecikir. Bunun için ikinci bir
saat var: `zamanlayici` iş akışı 30 dakika bekleyip taramayı başlatır ve kendini yeniden kurar. Bekleme sırasında
hiçbir sunucu çalışmaz, ücret ya da şifre gerektirmez. Ayarı:

1. Repoda **Settings → Environments** sayfasını aç. `zamanlayici` yoksa **New environment** ile bu adla oluştur.
2. `zamanlayici` ortamında **Wait timer** kutusunu işaretle, **30** yaz, **Save protection rules** de.
3. **Actions → Veteriner patoloji ilan taraması → Run workflow** ile bir kez `tara` çalıştır. Döngü kendiliğinden başlar.

Bekleme süresi ayarlı değilse zamanlayıcı kendini durdurur; art arda çalışıp durmaz.

## İsteğe bağlı ek güvenceler

| Secret adı | Ne işe yarar |
|---|---|
| `HEALTHCHECK_URL` | [healthchecks.io](https://healthchecks.io)'da ücretsiz bir kontrol oluştur: *Period 1 hour, Grace 2 hours*. Ping adresini bu secret'a yaz ve healthchecks'te Telegram ya da e-posta bildirimini aç. GitHub tamamen durursa haber verir. |
| `NTFY_TOPIC` | İkinci bildirim kanalı: telefona **ntfy** uygulamasını kur, tahmin edilmesi zor bir konu adı seç (ör. `vetpato-k3x9q`) ve uygulamada o konuya abone ol. |
| `EMAIL_TO`, `SMTP_USER`, `SMTP_PASS` | E-posta kopyası. Gmail için "uygulama şifresi" kullan. |
| `TELEGRAM_CHAT_ID` | Alıcı listesini elle sabitlemek istersen sohbet kimliklerini virgülle yaz (parolalı katılımı devre dışı bırakır). Normalde gerek yok. |

## Ayarlar

Bütün ayarlar `ayarlar.toml` dosyasında ve açıklamalı. GitHub'da dosyayı açıp kalem simgesiyle düzenlemen yeterli. Örnekler:
- Üniversite eklemek: dosyanın sonuna `[[universite]]`, `ad = "..."`, `url = "https://..."` satırlarını ekle.
- Olası veya MYO bildirimlerini kapatmak: `[eslesme]` bölümündeki ilgili ayarı `false` yap.
- Günlük özetin saatini değiştirmek: `gunluk_ozet_saati` (kapatmak için `-1`; önerilmez).

## Elle çalıştırma

**Actions → Run workflow** seçenekleri:
- `tara`: normal tarama (zamanlanmış çalışan da budur)
- `test-bildirim`: bildirim kanallarını dener
- `ilk-kurulum`: geriye dönük tarar ve özet gönderir ("gün" kutusuna örneğin 30 yaz)
- `kuru-deneme`: hiçbir şey göndermeden ve kaydetmeden dener. Sonuç çalıştırma kaydında görünür.
- `analiz`: "adres" kutusuna yazdığın ilan PDF'ini ya da sayfasını inceler ve sistemin onu nasıl değerlendirdiğini kayda yazar.
- `ornek-bildirim`: eşleşen ilanı "🧪 ÖRNEK BİLDİRİM" etiketiyle **yalnızca sana** (ilk kaydolan sohbet) gönderir.
  "adres" boş bırakılırsa son bulunan 3 gerçek ilan kullanılır. Bildirim biçimini görmek içindir.

Kendi bilgisayarında bir ilan PDF'inin nasıl değerlendirildiğini görmek için (Python 3.11+):
```
pip install -r requirements.txt
python -m vetpato analiz ilan.pdf
```

## Bilmen gerekenler
- GitHub'ın zamanlanmış görevleri yoğun saatlerde 5–20 dakika gecikebilir. İlanlar genelde 15 gün açık kaldığı için bu pratikte sorun yaratmaz.
- Resmî Gazete gece 00:00'da çıkar; o günün ilanları için bildirim genellikle 00:10–01:00 arasında gelir.
- Bazı üniversite siteleri yurt dışından erişimi engelliyor ya da duyurularını JavaScript ile yüklüyor. Erişilemeyen siteler günlük özette görünür. Bu siteler için de ilan Resmî Gazete'den yakalanır.
- `data/durum.json` sistemin hafızasıdır ve her taramadan sonra otomatik kaydedilir. Telegram sohbet kimliğin bu dosyada bot anahtarıyla şifrelenmiş olarak durur.
