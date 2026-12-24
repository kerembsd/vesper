# Vesper

[English](README.md) | **Türkçe**

**Claude Code, Codex ve Antigravity için sessiz, hızlı ve yerel-öncelikli ikinci beyin.**

Notların kendi Obsidian kasanda düz Markdown olarak kalır. SQLite indeksi, `.pyc` önbelleği ve çalışma durumu kasa dışındaki ayrı `state` klasöründe tutulur; kasan her zaman temiz ve düzenli kalır. Üçüncü parti bağımlılık yoktur (yalnızca Python 3.11+ standart kütüphanesi), telemetri yoktur ve yerel çalışmada dış ağ çağrısı yapılmaz.

```text
Vesper · 1.0.0
● Her şey yolunda

  Kasa        my-vault
  İstemciler  Claude Code · Codex · Antigravity  (3/3 etkin)
  İndeks      32 not · 904 KB · güncel
  Hafıza      sınır içinde  (Last-Session 1.841/3.000 · Threads 2.124/8.000)
  Bağlam      turn · 5.000 karakter · sır süzgeci açık
  Jev         kapalı (isteğe bağlı)
```

---

## İlkeler

- **Görünmeyen motor, keskin yüzey:** Güncelleme bildirimleri yok, sorunsuz durumda uzun uyarı duvarları yok, kasa içinde `.pyc` dosyası yok. Hızlı yerel kancalar (tur başına ~66–80 ms).
- **Kaynak bağlantılı hafıza:** Bağlam doğrudan senin Markdown notlarından çekilir, Top-K sonuçları SHA-256 ile doğrulanır, not görünürlüğü (`public` / `internal` / `private`) korunur ve doğrulanabilir oturum kayıtları (receipt) yazılır.
- **Ezbersiz yerel arama:** Türkçe ve İngilizce için ek/kök duyarlı arama, kapalı-sınıf soru ekleri temizliği, gövde-bazlı pasaj IDF puanlaması, bağlantı yoğunluğu demasyonu ve madde listesi duyarlı pencereleme — kasa-özel tek bir kural yok.
- **Temiz mimari:** `beyin/` altındaki 71 Python dosyasının tamamı sıkı bir DAG yapısındadır (sıfır döngüsel bağımlılık).

---

## Hızlı Kurulum

Gereksinim: **Python 3.11+** (yalnızca standart kütüphane, `pip install` gerekmez).

```sh
# 1. Kurulumu önizle (hiçbir dosya yazmaz)
python3 -B kur.py --vault /yol/kasa --state /yol/state --plan

# 2. Kasaya kur
python3 -B kur.py --vault /yol/kasa --state /yol/state

# 3. İlk indeksi ve pasaj önbelleğini oluştur
(cd /yol/kasa && python3 beyin.py sync --passages)
```

### Dil

Ajanın senin dilinde iletişim kurması için **ek bir ayar yapmana gerek yoktur:**

- **Ajanla sohbet:** Hangi dilde yazarsan ajan (Claude Code, Codex veya Antigravity) o dilde yanıt verir ve dil tercihini `Core.md` içine kaydedip sonraki oturumlarda da korur.
- **CLI çıktıları:** Sağlık kartı (`doctor`), eşitleme özeti (`sync`) ve yerel arama (`ara` / `search`) sistem diline göre otomatik olarak Türkçe veya İngilizce görünür; istenirse `VESPER_LANG=tr` veya `VESPER_LANG=en` ile seçilebilir.
- **Farklı dilde notlar (isteğe bağlı):** Notların ile sohbet ettiğin dil farklıysa (ör. sohbet Türkçe, notlar İngilizce), boş aramalarda çeviriyle yeniden denemesi için `python3 beyin.py preferences --note-language en` tanımlayabilirsin.

> **Not:** Yönetilen beceri yönergeleri (`beceriler/`), başlangıç şablonları ve ayrıntılı `--verbose` dökümü şu an Türkçe yazılmıştır; makine okunur `--json` çıktıları İngilizcedir. Güncel modeller beceri yönergelerini konuşma dilinden bağımsız olarak sorunsuz okur.

### Kaldırma

Tüm kullanıcı notlarını koruyarak Vesper dosyalarını temizce kaldırır:

```sh
python3 -B kur.py --vault /yol/kasa --state /yol/state --uninstall
```

---

## Temel Komutlar

Kurulu kasa kökünden çalıştırılır. Etkileşimli terminallerde sade insan çıktısı (`NO_COLOR` destekli), boru/otomasyon veya `--json` ile kararlı JSON çıktısı verir.

| Komut | Ne yapar |
|---|---|
| `python3 beyin.py` *(veya `doctor`, `saglik`)* | Tek ekranlık sade sağlık kartı (ayrıntı için `--verbose`, otomasyon için `--json`) |
| `python3 beyin.py ara [sorgu]` | Çevrimdışı, salt-okunur yerel arama (sorgusuz çalıştırılırsa etkileşimli `ara ›` kipi) |
| `python3 beyin.py sync [--passages]` | Markdown notlarını SQLite indeksine eşitler; isteğe bağlı pasaj önbelleğini hazırlar |
| `python3 beyin.py context --harness <istemci> "..."` | Ajanların kullandığı kaynak bağlantılı bağlam çekimi (`--no-sync` ile salt-okunur hız) |
| `python3 beyin.py note-read / note-edit / note-create` | SHA-256 çakışma korumalı ve yazım kayıtlı güvenli not işlemleri |
| `python3 beyin.py receipt ...` | Tekrarlanabilir (idempotent), kaynak bağlantılı oturum iş kaydı |
| `python3 beyin.py companion-compact` | Eski `Last-Session.md` / `Threads.md` kayıtlarını tek karakter silmeden arşive taşır |
| `python3 beyin.py bagla / ayir / durum` | Kasa dışındaki kod depolarını (ör. `~/Projects/<proje>`) kasaya köprüler |
| `python3 beyin.py jev status` | İsteğe bağlı harici Jev danışmanı (varsayılan kapalı, kapalıyken 0 ms yük) |

Arama örnekleri:

```sh
python3 beyin.py ara "mimari kararlar"
python3 beyin.py ara --client claude --limit 5 --project "Vesper" "performans"
python3 beyin.py ara --json "yerel arama"
```

Bağımsız salt-okunur başlatıcı (macOS’ta çift tıklanan `arama/Arama.command` dosyası da bunu kullanır):

```sh
python3 arama/local_search.py --vault /yol/kasa "sorgu"
```

---

## Kasa ve Proje Sınırı

- **Notlar ve kararlar** Obsidian kasanda (`<kasa>/`) yaşar.
- **Uygulama kodları ve Git depoları** kasa dışında (`~/Projects/<proje>/`) durur ve `beyin.py bagla` ile kasaya bağlanır.
- **SQLite indeksi, kanca kuyrukları ve `pycache`** yalnızca harici `--state` klasöründe tutulur.

---

## Depo Düzeni

```text
vesper/
├── kur.py         # Kurulum, önizleme (--plan) ve kaldırma aracı
├── VERSION        # Sürüm damgası (1.0.0)
├── beyin/         # Standart kütüphaneli Python paketi (71 modül, döngüsüz)
├── beceriler/     # 4 yönetilen ajan becerisi (beyin, beyin-doktor, beyin-kontrol, veri-cek)
└── arama/         # Bağımsız salt-okunur arama başlatıcısı ve macOS Arama.command
```

## Lisans

[MIT](LICENSE) — [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) temel alınarak bağımsızlaştırılmıştır; tüm dış sürüm güncelleyicileri kaldırılmıştır.
