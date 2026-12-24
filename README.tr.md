# Vesper

[English](README.md) | **Türkçe**

**Claude Code, Codex ve Antigravity için sessiz, hızlı ve yerel-öncelikli ikinci beyin.**

Notların kendi Obsidian kasanda düz Markdown olarak kalır. SQLite indeksi, `.pyc` önbelleği ve çalışma durumu kasa dışındaki ayrı `state` klasöründe tutulur; kasan her zaman temiz ve düzenli kalır. Üçüncü parti bağımlılık yoktur (yalnızca Python 3.11+ standart kütüphanesi), telemetri yoktur ve yerel çalışmada dış ağ çağrısı yapılmaz.

```text
Vesper · 1.0.0
● All good

  Vault       my-vault
  Clients     Claude Code · Codex · Antigravity  (3/3 active)
  Index       32 notes · 904 KB · up to date
  Memory      within limits  (Session 1,841/3,000 · Threads 2,124/8,000)
  Context     turn · 5,000 chars · secret filter on
  Jev         off (optional)
```

---

## İlkeler

- **Görünmeyen motor, keskin yüzey:** Güncelleme bildirimleri yok, sorunsuz durumda uzun uyarı duvarları yok, emoji ve kalabalık yok, kasa içinde `.pyc` dosyası yok. Hızlı yerel kancalar (tur başına ~66–80 ms).
- **Kaynak bağlantılı hafıza:** Bağlam doğrudan senin Markdown notlarından çekilir, Top-K sonuçları SHA-256 ile doğrulanır, not görünürlüğü (`public` / `internal` / `private`) korunur ve doğrulanabilir oturum kayıtları (receipt) yazılır.
- **Ezbersiz yerel arama:** Türkçe ve İngilizce için ek/kök duyarlı arama, kapalı-sınıf soru ekleri temizliği, gövde-bazlı pasaj IDF puanlaması, bağlantı yoğunluğu demasyonu ve madde listesi duyarlı pencereleme — kasa-özel tek bir kural yok.
- **Temiz mimari:** `vesper/` altındaki 71 Python dosyasının tamamı sıkı bir DAG yapısındadır (sıfır döngüsel bağımlılık).

---

## Hızlı Kurulum

Gereksinim: **Python 3.11+** (yalnızca standart kütüphane, `pip install` gerekmez).

```sh
# 1. Kurulumu önizle (hiçbir dosya yazmaz)
python3 -B install.py --vault /yol/kasa --state /yol/state --plan

# 2. Kasaya kur
python3 -B install.py --vault /yol/kasa --state /yol/state

# 3. İlk indeksi ve pasaj önbelleğini oluştur
(cd /yol/kasa && python3 vesper.py sync --passages)
```

### Temiz Kasa Düzeni

Obsidian'da görünen her şey sade, İngilizce ve emojisizdir:

```text
my-vault/
├── AGENTS.md      # Ajan yönergeleri
├── CLAUDE.md      # Claude Code giriş yönergeleri
├── vesper.py      # Kasa CLI başlatıcısı
└── memory/
    ├── Core.md    # Kimlik ve kalıcı tercihler
    ├── Rules.md   # Her oturumda yüklenen ortak kurallar
    ├── Session.md # Aktif oturum devir kartı (sınır 3.000 karakter)
    ├── Threads.md # Açık ve kapanan konular (sınır 8.000 karakter)
    └── Journal.md # Ortak gözlemler ve açık sorular
```

Çalışma betikleri ve yönetilen beceriler gizli klasörlerde tutulur: `.agents/skills/{vesper, vesper-doctor, vesper-audit, vesper-import}/SKILL.md` ve `.claude/scripts/vesper/`. Kişi şablonu (`templates/person.md`) isteğe bağlıdır ve varsayılan olarak kapalıdır; açmak için `python3 vesper.py preferences --person-template seed` kullanılır.

### Dil

Vesper sistem yüzeyini tek ve sade bir dilde tutarken hafızanın doğal olarak çok dilli kalmasını sağlar:

- **İngilizce sistem katmanı:** Tüm sistem talimatları, CLI çıktıları, hata mesajları, hook’lar, teknik şemalar, `--json` sözleşmeleri ve başlangıç dosya adları her zaman İngilizcedir. Arayüz dili seçimi, otomatik locale algılaması ve `VESPER_LANG` ayarı yoktur.
- **Doğal sohbet ve hafıza:** Notların, hafıza içeriğin ve ajan yanıtların konuştuğun dili doğal olarak takip eder. Mevcut notlar asla çevrilmez.
- **Yerleşik Türkçe ve İngilizce arama:** Türkçe ve İngilizce için ek/kök duyarlı arama, normalizasyon ve anlamlı eşleşme desteği ek çeviri çağrısı, model, bağımlılık veya çalışma zamanı yükü olmadan yerleşik olarak korunur.
- **Farklı dilde notlar (isteğe bağlı):** Notların ile sohbet ettiğin dil farklıysa (ör. sohbet Türkçe, notlar İngilizce), boş aramalarda çeviriyle yeniden denemesi için `python3 vesper.py preferences --note-language en` tanımlayabilirsin.

### Kaldırma

Tüm kullanıcı notlarını koruyarak Vesper dosyalarını temizce kaldırır:

```sh
python3 -B install.py --vault /yol/kasa --state /yol/state --uninstall
```

---

## Temel Komutlar

Kurulu kasa kökünden çalıştırılır. Etkileşimli terminallerde sade insan çıktısı (`NO_COLOR` destekli), boru/otomasyon veya `--json` ile kararlı JSON çıktısı verir.

| Komut | Ne yapar |
|---|---|
| `python3 vesper.py` *(veya `doctor`, `health`, `saglik`)* | Tek ekranlık sade sağlık kartı (ayrıntı için `--verbose`, otomasyon için `--json`) |
| `python3 vesper.py search [sorgu]` *(veya `ara`)* | Çevrimdışı, salt-okunur yerel arama (sorgusuz çalıştırılırsa etkileşimli `search ›` kipi) |
| `python3 vesper.py sync [--passages]` | Markdown notlarını SQLite indeksine eşitler; isteğe bağlı pasaj önbelleğini hazırlar |
| `python3 vesper.py context --harness <istemci> "..."` | Ajanların kullandığı kaynak bağlantılı bağlam çekimi (`--no-sync` ile salt-okunur hız) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 çakışma korumalı ve yazım kayıtlı güvenli not işlemleri |
| `python3 vesper.py receipt ...` | Tekrarlanabilir (idempotent), kaynak bağlantılı oturum iş kaydı |
| `python3 vesper.py companion-compact` | Eski `Session.md` / `Threads.md` kayıtlarını tek karakter silmeden `memory/Archive/` altına taşır |
| `python3 vesper.py link / unlink / status` | Kasa dışındaki kod depolarını (ör. `~/Projects/<proje>`) kasaya köprüler *(Türkçe takma adlar: `bagla` / `ayir` / `durum`)* |
| `python3 vesper.py jev status` | İsteğe bağlı harici Jev danışmanı (varsayılan kapalı, kapalıyken 0 ms yük) |

Arama örnekleri:

```sh
python3 vesper.py search "mimari kararlar"
python3 vesper.py search --client claude --limit 5 --project "Vesper" "performans"
python3 vesper.py search --json "yerel arama"
```

Bağımsız salt-okunur başlatıcı (macOS’ta çift tıklanan `search/Search.command` dosyası da bunu kullanır):

```sh
python3 search/local_search.py --vault /yol/kasa "sorgu"
```

---

## Kasa ve Proje Sınırı

- **Notlar ve kararlar** Obsidian kasanda (`<kasa>/`) yaşar; proje notları `projects/<proje>/`, kalıcı kavramlar `knowledge/` altında durur.
- **Uygulama kodları ve Git depoları** kasa dışında (`~/Projects/<proje>/`) durur ve `vesper.py link` ile kasaya bağlanır.
- **SQLite indeksi, kanca kuyrukları ve `pycache`** yalnızca harici `--state` klasöründe tutulur.

---

## Depo Düzeni

```text
vesper/
├── LICENSE
├── README.md
├── README.tr.md
├── VERSION        # Sürüm damgası (1.0.0)
├── install.py     # Kurulum, önizleme (--plan) ve kaldırma aracı
├── search/
│   ├── Search.command
│   └── local_search.py
├── skills/
│   ├── vesper.md
│   ├── vesper-doctor.md
│   ├── vesper-audit.md
│   └── vesper-import.md
├── vesper/        # Standart kütüphaneli Python paketi (71 dosya, sıkı DAG)
└── tests/         # Birim, yaşam döngüsü, arama, güvenlik ve eşzamanlılık testleri
```

## Lisans

[MIT](LICENSE) — [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) temel alınarak bağımsızlaştırılmıştır; tüm dış sürüm güncelleyicileri kaldırılmıştır.
