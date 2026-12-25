<p align="center"><img src="assets/vesper-banner.svg" alt="Vesper — Claude Code, Codex ve Antigravity için yerel Markdown hafızası" width="100%"></p>

<p align="center"><a href="README.md">English</a> &middot; <strong>Türkçe</strong> &nbsp;|&nbsp; Python 3.11+ stdlib &nbsp;|&nbsp; Sıfır bağımlılık &nbsp;|&nbsp; <a href="LICENSE">MIT Lisansı</a></p>

Vesper, Claude Code, Codex ve Antigravity'ye düz Markdown dosyaları üzerine kurulu **yerel ve özel bir hafıza** kazandırır. Tüm notların kendi Obsidian kasanda kalır; istediğin zaman okuyup düzenleyebilirsin. Hesap açman gerekmez, gizli bulut eşitlemesi yoktur ve sen açıkça izin vermedikçe hiçbir veri bilgisayarından dışarı çıkmaz.

## Neden Vesper?

- **Notların tamamen sana ait** — tek gerçek kaynak Markdown'dır. Vesper'i kaldırsan bile kişisel notlarına dokunulmaz.
- **Sohbetler arası kopmayan hafıza** — tercihlerin, açık konuların, kararların ve öğrendiklerin yeni sohbetlere taşınır.
- **Net gizlilik sınırı** — SQLite indeksi, önbellekler ve çalışma durumu kasa dışındaki ayrı `--state` klasöründe tutulur.
- **Doğal kullanım** — Türkçe, İngilizce veya istediğin dilde yaz. Yerleşik Türkçe ve İngilizce kök/ek duyarlı arama ile notlarını kolayca bul.

## Hızlı Başlangıç (Ajanınla Kur)

Vesper'i kurmak için terminal komutu ezberlemene gerek yok.

1. **Bir klasör aç veya oluştur** (örneğin boş bir Obsidian kasası).
2. **Aşağıdaki bağlantıyı ajanına gönder** (Claude Code, Codex veya Antigravity):
   > `https://github.com/kerembsd/vesper` — *Bu klasöre Vesper'i kur.*
3. **Kısa tanışma sorularını yanıtla:** ajanın kurulumu tamamlar, çalışma tarzını öğrenmek için birkaç kısa soru sorar ve isteğe bağlı özellikleri seninle seçer.
4. **Çalıştığını doğrula:** aynı klasörde **yeni bir sohbet aç** ve şunu sor:
   > *"Ben kimim?"*

Ajan seni az önce paylaştığın bilgilerle hatırlıyorsa Vesper hazır demektir.

<details>
<summary><strong>Ajanlar için kurulum protokolü (4 adım)</strong></summary>

Bir kullanıcı senden bu depodaki Vesper'i hedef bir klasöre kurmanı istediğinde:

1. **Kasa dışından kur:** Depoyu hedef kasanın **dışına** indir (ör. geçici klasör veya `~/Projects/vesper`). `python3 -B install.py --vault <hedef-kasa> --state <kasa-dışı-state>` komutunu çalıştırıp ardından `(cd <hedef-kasa> && python3 vesper.py sync --passages)` ile ilk indeksi oluştur. Kullanıcıdan Python komutu çalıştırmasını isteme.
2. **Hemen kalibre et:** Kurulum biter bitmez, `memory/Core.md` boş olduğu için kullanıcının dilinde 4–5 kısa soru sor (hitap/dil ve ana odak, eleme kriterleri, ton/kalite çıpaları, bilinen kör noktalar ve düşünme ortağı beklentisi). Yanıtları `memory/Core.md` dosyasına yazıp `python3 vesper.py sync` çalıştır.
3. **Opsiyonel özellikleri sun:** Aşağıdaki isteğe bağlı özellikleri sade bir dille listele ve yalnızca kullanıcının seçtiklerini aç:
   - *Temel:* **iPhone Mobile Inbox**, **Eski Sohbetlerden Hafıza Aktarımı** (`/vesper-import`), **Gizli Veri Filtresi** ve **Dış Kod Deposu Bağlama**.
   - *Gelişmiş:* **Jev / Laya Danışmanı**, **Not Dili**, **Kişi Şablonu** ve **Oturum / Bağlam İnce Ayarları** (`parallel_sessions`, `context_dedupe`, `context_fill`, `chat_trace`).
4. **Yeni sohbette doğrulama iste:** Kayıt ve senkronizasyon bitince kullanıcıya açıkça *"Şimdi yeni bir sohbet aç ve bana 'Ben kimim?' diye sor"* de.

</details>

## Günlük Kullanım (Terminal Gerekmez)

Kurulumdan sonra sohbet ekranında `/` yazarak veya doğrudan günlük dille istediğini söyleyebilirsin. Arka plandaki işlemleri ajanın senin yerine yürütür.

| Komut (`/`) | Ne işe yarar? | Günlük dil örnekleri |
|---|---|---|
| `/vesper` | Kasada arama yapar, not ve görev oluşturur/günceller, oturum çıktısını kaydeder | *"Bu kararı not al"*, *"Kasada … ara"*, *"Görev ekle"* |
| `/vesper-doctor` | İndeks, kancalar ve kasa sağlığını kontrol eder | *"Kasa sağlıklı mı?"*, *"Hafıza neden çalışmıyor?"* |
| `/vesper-audit` | Hafızadaki bilgilerin kaynaklarla uyumlu olup olmadığını salt-okunur denetler | *"Hafızayı denetle"*, *"Bu not güncel mi?"* |
| `/vesper-import` | ChatGPT, Claude veya Gemini'nin seni tanıdığı bilgileri Vesper'e taşır | *"ChatGPT'deki hafızamı aktar"* |

## İsteğe Bağlı Özellikler

Tüm opsiyonel özellikler **varsayılan olarak kapalıdır**. Kurulum sırasında veya daha sonra ajanına söyleyip istediğini açabilirsin.

### Temel özellikler
- **iPhone Mobile Inbox** — iPhone'da yazı veya sesli dikteyle çevrimdışı not al; Mac açıldığında iCloud Drive üzerinden otomatik olarak Vesper'e aktarılsın (sunucu ve API maliyeti yok). Ayrıntılar: [docs/MOBILE-INBOX.tr.md](docs/MOBILE-INBOX.tr.md).
- **Eski Sohbetlerden Hafıza Aktarımı (`/vesper-import`)** — ChatGPT, Claude veya Gemini'deki bağlamını rehberli soru-cevap turlarıyla Vesper'e taşır.
- **Gizli Veri Filtresi** — API anahtarı ve şifre gibi hassas verileri notlara yazılırken algılar ve maskeler veya engeller.
- **Dış Kod Deposu Bağlama** — kaynak kodu kasa dışında tutarken projelerini Vesper'e bağlar; kararlar ve bağlam birlikte yürür.

### Gelişmiş özellikler
- **Jev / Laya Danışmanı** — bağlam sıralama ve kaynak doğrulama için isteğe bağlı harici veya yerel (Laya) danışman. Kapalıyken hiçbir ek yük oluşturmaz.
- **Not Dili** — kasanın ana dilini belirler; boş yerel aramalarda konu sözcüklerini çevirip yeniden aramayı önerir.
- **Kişi Şablonu** — kişi notları için hazır `templates/person.md` şablonu ekler.
- **Oturum / Bağlam İnce Ayarları** — `parallel_sessions` (paralel oturum uyarısı), `context_dedupe` (aynı oturumda tekrar bağlamı azaltma), `context_fill` (bağlam doluluk uyarısı) ve `chat_trace` (isteğe bağlı kısa konuşma izi; tam transkript saklanmaz).

## Kasa Düzeni

```text
my-vault/
├── AGENTS.md      # Ajan yönergeleri
├── CLAUDE.md      # Claude Code giriş yönergeleri
├── vesper.py      # Kasa CLI başlatıcısı (ajanlar ve gelişmiş kullanıcılar için)
└── memory/
    ├── Core.md    # Kimliğin ve çalışma tercihlerin
    ├── Rules.md   # Her oturumda yüklenen ortak kurallar
    ├── Session.md # Aktif oturum devir kartı
    ├── Threads.md # Açık ve kapanan konular
    └── Journal.md # Ortak gözlemler ve açık sorular
```

- Notlar, kararlar ve günlük özetler `notes/`, `knowledge/` ve `daily/` klasörlerinde durur.
- Çalışma kodu ve `/` becerileri `.claude/scripts/vesper/` ve `.agents/skills/` altında tutulur.
- Kaynak kod ve Git depoları kasa dışında durur, bağlantı ile kasaya dahil edilir.
- Vesper kaldırıldığında kullanıcı notlarına dokunulmaz.

## Gizlilik ve Sınırlar

- **Markdown yerelde kalır:** hesap, telemetri veya gizli bulut senkronizasyonu yoktur.
- **Kesin `--state` ayrımı:** SQLite indeksi, önbellekler ve kayıtlar kasa dışında tutulur.
- **Görünürlük ve güven kapıları:** tüm kayıtlar `public`, `internal` ve `private` görünürlüğünü, SHA-256 doğrulamasını ve gizli veri filtresini uygular. Kişisel Mobile Inbox notları varsayılan olarak `remote_allowed: false` ile saklanır.

<details>
<summary><strong>Gelişmiş / Manuel CLI Referansı</strong></summary>

Python 3.11+ gerektirir. Komutlar aksi belirtilmedikçe kasa kökünden çalıştırılır. Etkileşimli terminallerde kısa metin (`NO_COLOR` destekli), otomasyon veya `--json` ile JSON döner.

### Kurulum ve kaldırma

```sh
# Önizleme (dosya yazmaz)
python3 -B install.py --vault /yol/kasa --state /yol/state --plan

# Kasaya kur
python3 -B install.py --vault /yol/kasa --state /yol/state

# Arama indeksini ve pasaj önbelleğini oluştur
(cd /yol/kasa && python3 vesper.py sync --passages)

# Kullanıcı notlarına dokunmadan kaldır
python3 -B install.py --vault /yol/kasa --state /yol/state --uninstall
```

### Temel CLI komutları

| Komut | Görevi |
|---|---|
| `python3 vesper.py` (`doctor`, `health`) | Sağlık özeti (ayrıntı için `--verbose`, otomasyon için `--json`) |
| `python3 vesper.py search [sorgu]` | Çevrimdışı, salt-okunur yerel arama |
| `python3 vesper.py sync [--search] [--passages]` | Markdown notlarını eşitler (`--search` / `--passages` önbelleği hazırlar) |
| `python3 vesper.py context --harness <istemci> "..."` | Kaynak bağlantılı bağlam araması (`--no-sync` indekslemeyi atlar) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 çakışma korumalı not işlemleri |
| `python3 vesper.py receipt ...` | Tekrarlanabilir (idempotent), kaynak bağlantılı oturum çıktısı |
| `python3 vesper.py companion-compact` | Eski `Session.md` ve `Threads.md` kayıtlarını `memory/Archive/` altına taşır |
| `python3 vesper.py link / unlink / status` | Dış kod depolarını Gate üzerinden bağlar |
| `python3 vesper.py recap --human` | Günlük özet (daha uzun aralık için `--days N`) |
| `python3 vesper.py learn --review` | Bekleyen öğrenimleri inceler |
| `python3 vesper.py preferences ...` | `secret_filter`, `--note-language`, `--person-template`, `--parallel-sessions`, `--context-dedupe`, `--context-fill` ayarları |
| `python3 vesper.py jev status` | İsteğe bağlı Jev / Laya danışmanı (varsayılan kapalı) |
| `python3 vesper.py mobile-inbox <action>` | İsteğe bağlı çevrimdışı iCloud Drive gelen kutusu ([docs/MOBILE-INBOX.tr.md](docs/MOBILE-INBOX.tr.md)) |

Bağımsız salt-okunur arama:

```sh
python3 search/local_search.py --vault /yol/kasa "sorgu"
```

</details>

## Lisans

[MIT](LICENSE). [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) temel alınarak geliştirildi.
