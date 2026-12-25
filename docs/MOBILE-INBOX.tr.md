# Mobile Inbox (Türkçe Kurulum Rehberi)

iPhone'dan yazı veya sesli dikteyle aldığın kişisel notları iCloud Drive üzerinden Vesper'e **isteğe bağlı ve çevrimdışı öncelikli** olarak aktarma rehberi.

## Nasıl Çalışır?

1. iPhone'da tek dokunuşla bir Kestirme (Shortcut) çalıştırırsın; notunu yazar veya dikte edersin.
2. Kestirme, notu ayrı bir UTF-8 `.json` dosyası olarak iCloud Drive'daki `Vesper/Mobile Inbox` klasörüne kaydeder. İnternet yoksa dosya telefonda bekler ve bağlantı gelince eşitlenir.
3. Mac'te `launchd` girişte ve varsayılan olarak **120 saniyede bir** kısa, tek seferlik bir Python işlemi çalıştırır.
4. Yeni ve doğrulanmış notlar `notes/personal/` klasörüne aktarılır ve Vesper indeksine eklenir. Gelen kutusu boş veya değişmemişse işlem anında çıkar.
5. **Sunucu, açık port, ek paket, LLM çağrısı veya API maliyeti yoktur.** Mobil `.json` dosyaları asla otomatik silinmez.

## Gizlilik Sınırları

- iCloud Drive'da **yalnızca** `Vesper/Mobile Inbox` klasörü bulunur.
- Vesper vault'u, SQLite indeksi, cache, anahtarlar ve yerel aktarım defteri (`<state>/mobile_inbox/`) **sadece Mac'te** kalır.
- Aktarılan kişisel notlar `visibility: "internal"` ve `remote_allowed: false` ile işaretlenir. Yerel aramada (`search`, `context`) bulunur ama dış danışmanlara (Jev vb.) varsayılan olarak gönderilmez.
- Not metni (Türkçe veya başka bir dil) **değiştirilmez, özetlenmez, yeniden yazılmaz.** `captured_at` telefonun gerçek not alma zamanını (UTC), `created_at` / `updated_at` ise Vesper'in deterministik aktarım zamanını tutar.

## iPhone Kestirmesi (iOS Shortcuts) Kurulumu

### 1. iCloud Drive Klasörünü Hazırla
- iPhone'da **Dosyalar (Files) → iCloud Drive** içinde `Vesper` klasörü, onun içinde `Mobile Inbox` klasörü oluştur.
- Mac'te bu klasör şu yola denk gelir:
  `~/Library/Mobile Documents/com~apple~CloudDocs/Vesper/Mobile Inbox`

### 2. Kestirme Oluştur (Yazı veya Dikte)
1. **Kestirmeler (Shortcuts)** uygulamasını aç ve **+** ile yeni kestirme oluştur (ör. `Vesper Not`).
2. **Eylem 1 — Girdiyi al:**
   - **Yazılı not için:** *Girdi İste (Ask for Input)* → Tür: `Metin (Text)`, İstem: `Not`.
   - **Sesli dikte için:** *Metni Dikte Et (Dictate Text)* → Dil: `Türkçe` (veya istediğin dil).
3. **Eylem 2 — Benzersiz kimlik:** *UUID Oluştur (Create UUID)* → Sonucu `UUID` olarak kullan.
4. **Eylem 3 — Zaman damgası:** *Tarih (Date)* → *Tarihi Biçimlendir (Format Date)*:
   - Tarih Biçimi: `Özel (Custom)`
   - Biçim Dizisi: `yyyy-MM-dd'T'HH:mm:ss'Z'`
   - Saat Dilimi: `GMT` / `UTC`
5. **Eylem 4 — Sözlük (Dictionary):** Aşağıdaki alanları ekle:
   - `schema` (Sayı): `1`
   - `uuid` (Metin): `[UUID]`
   - `captured_at` (Metin): `[Biçimlendirilmiş Tarih]`
   - `text` (Metin): `[Sağlanan Girdi / Dikte Edilen Metin]`
   - `input_mode` (Metin): `text` (dikte kestirmesinde `dictation`)
   - `device` (Metin): `iPhone`
   *(İsteğe bağlı: `title` veya `tags` listesi ekleyebilirsin.)*
6. **Eylem 5 — JSON dosyası olarak kaydet:**
   - *Dosyayı Kaydet (Save File)* → Dosya İçeriği: `[Sözlük]` (iOS Shortcuts `Dictionary`'yi JSON olarak serileştirir)
   - "Nerede Kaydedileceğini Sor" seçeneğini **kapat**
   - Hedef yol: `iCloud Drive/Vesper/Mobile Inbox/`
   - Alt yol / Dosya adı: `[UUID].json`
   - İstersen *"Üzerine Yaz"* seçeneğini **kapat**.
7. İpucu: Kestirmeyi Ana Ekran'a widget olarak, Kilit Ekranı'na veya Action Button'a atayarak tek tuşla not alabilirsin.

## Mac Tarafında Kurulum ve Komutlar

En kolay yol ajanına **"Mobile Inbox'ı kur"** demektir; kurulumu ve durum kontrolünü senin yerine yapar. İstersen vault kök dizininde aşağıdaki komutları manuel de çalıştırabilirsin:

```sh
# İsteğe bağlı kurulum (launchd: girişte ve 120 sn'de bir)
python3 vesper.py mobile-inbox enable

# Farklı bir gelen kutusu klasörü veya aralık ile kurmak için
python3 vesper.py mobile-inbox enable --inbox-dir "/yol/Mobile Inbox" --interval 120

# Durum ve sayılar (submitted / imported / pending / duplicate / rejected)
python3 vesper.py mobile-inbox status

# Hemen tek seferlik aktarım çalıştır
python3 vesper.py mobile-inbox run

# Bekleyen veya secret_filter kapalıyken reddedilen kayıtları yeniden dene
python3 vesper.py mobile-inbox retry

# Kapat (launchd işini kaldırır; notlara ve geçmişe dokunmaz)
python3 vesper.py mobile-inbox disable
```

## Durum ve Güvenlik Özeti

- Aynı UUID + aynı içerik → `duplicate` (çoğaltmaz).
- Aynı UUID + farklı içerik → `rejected` (`uuid_conflict`, mevcut notun üzerine yazmaz).
- Eşitlenmekte olan `.icloud` dosyaları ve `settle_seconds` (varsayılan `2.0` sn) içindeki yeni dosyalar → `pending`.
- Yarım/bozuk JSON → `invalid_json` olarak reddedilir; dosya iCloud tarafından tamamlanıp boyutu/zamanı değiştiğinde otomatik yeniden okunur.
- `secret_filter` açıksa gizli anahtarlar maskelenir; kapalıysa gizli veri içeren notlar diske yazılmadan reddedilir (`secret_rejected`).
- Paralel çalıştırmada ikinci işlem `busy` durumuyla güvenle çıkar.

## Doğrulama Notu

Otomatik testler (`tests/test_mobile_inbox.py`) ve performans ölçümleri (`benchmarks/mobile_inbox_bench.py`) **çevrimdışı geçici klasörlerle** doğrulandı. Gerçek iPhone + iCloud Drive eşitleme zamanlaması ve iOS Kestirme adımları gerçek cihazda henüz test edilmedi; etkinleştirdikten sonra kendi iPhone'undan tek bir deneme notuyla doğrulaman önerilir.
