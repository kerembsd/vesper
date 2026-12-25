<p align="center"><img src="assets/vesper-banner.svg" alt="Vesper — Claude Code, Codex ve Antigravity için yerel Markdown hafızası" width="100%"></p>

<p align="center"><a href="README.md">English</a> &middot; <strong>Türkçe</strong> &nbsp;|&nbsp; Python 3.11+ stdlib &nbsp;|&nbsp; Sıfır bağımlılık &nbsp;|&nbsp; <a href="LICENSE">MIT Lisansı</a></p>

Claude Code, Codex ve Antigravity için yerel Markdown hafızası. Notlar Obsidian kasasında kalır; SQLite indeksi, önbellekler ve çalışma durumu kasa dışındaki ayrı `--state` klasöründe tutulur.

## Neden Vesper

- **Tek gerçek kaynak Markdown'dır** — notlar Obsidian kasasında kalır; kaldırma sırasında hiçbir kullanıcı notuna dokunulmaz.
- **Kesin sınır** — SQLite indeksi, önbellekler ve kanca kuyrukları yalnızca `--state` klasöründe tutulur; kasanın veya kod depolarının içine girmez.
- **Doğrulanmış yerel arama** — SHA-256 doğrulamalı top-K teslim, `public`/`internal`/`private` görünürlük kapıları, gizli veri filtresi ve yerleşik İngilizce + Türkçe kök/ek duyarlı arama.

## Kurulum

Python 3.11+ gerektirir.

```sh
# Yapılacak kurulumu önizle (dosya yazmaz)
python3 -B install.py --vault /yol/kasa --state /yol/state --plan

# Kasaya kur
python3 -B install.py --vault /yol/kasa --state /yol/state

# Arama indeksini ve pasaj önbelleğini oluştur
(cd /yol/kasa && python3 vesper.py sync --passages)
```

Notlara dokunmadan kaldırmak için:

```sh
python3 -B install.py --vault /yol/kasa --state /yol/state --uninstall
```

## Kasa düzeni

```text
my-vault/
├── AGENTS.md      # Ajan yönergeleri
├── CLAUDE.md      # Claude Code giriş yönergeleri
├── vesper.py      # Kasa CLI başlatıcısı
└── memory/
    ├── Core.md    # Kimlik ve kalıcı tercihler
    ├── Rules.md   # Her oturumda yüklenen ortak kurallar
    ├── Session.md # Aktif oturum devir kartı
    ├── Threads.md # Açık ve kapanan konular
    └── Journal.md # Ortak gözlemler ve açık sorular
```

- Eşitlenen çıktılar ve günlük notlar düz `knowledge/` ve `daily/` klasörlerine yazılır.
- Çalışma kodu ve beceriler `.claude/scripts/vesper/` ve `.agents/skills/` altında durur.
- Notlar herhangi bir dilde yazılabilir; Türkçe ve İngilizce kök/ek duyarlı arama yerleşiktir. Sistem komutları, hatalar ve şemalar her zaman İngilizcedir.
- `python3 vesper.py preferences --note-language <kod>` ile kasanın not dilini belirleyebilirsin. Yerel `context` araması boş dönerse Vesper, konu sözcüklerini çevirip `--also` ile tekrar aramanı önerir. Çeviriyi ve ikinci aramayı otomatik yapmaz.
- `python3 vesper.py preferences --person-template seed` komutu `templates/person.md` şablonunu ekler.

## Komutlar

Kasa kökünden çalıştırılır. Etkileşimli terminallerde kısa metin (`NO_COLOR` destekli), boru/otomasyon veya `--json` ile JSON döner.

| Komut | Görevi |
|---|---|
| `python3 vesper.py` (`doctor`, `health`) | Sağlık özeti (ayrıntı için `--verbose`, otomasyon için `--json`) |
| `python3 vesper.py search [sorgu]` | Çevrimdışı, salt-okunur yerel arama (sorgusuz etkileşimli istem açar) |
| `python3 vesper.py sync [--search] [--passages]` | Markdown notlarını eşitler (`--search` arama indeksini; `--passages` pasajları da hazırlar) |
| `python3 vesper.py context --harness <istemci> "..."` | Kaynak bağlantılı bağlam araması (`--no-sync` indekslemeyi atlar) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 çakışma korumalı ve yazım kayıtlı not işlemleri |
| `python3 vesper.py receipt ...` | Tekrarlanabilir (idempotent), kaynak bağlantılı oturum çıktısı kaydı |
| `python3 vesper.py companion-compact` | Eski `Session.md` ve `Threads.md` kayıtlarını `memory/Archive/` altına taşır |
| `python3 vesper.py link / unlink / status` | Dış kod depolarını Gate üzerinden bağlar (`gate setup` kancaları kurar) |
| `python3 vesper.py recap --human` | Günlük özet (daha uzun aralık için `--days N`) |
| `python3 vesper.py learn --review` | Bekleyen öğrenimleri listeler (`--json` veya `--human`) |
| `python3 vesper.py jev status` | İsteğe bağlı Jev danışmanı (varsayılan kapalı, kapalıyken ek yük yok) |
| `python3 vesper.py mobile-inbox <action>` | İsteğe bağlı çevrimdışı iCloud Drive gelen kutusu ([docs/MOBILE-INBOX.tr.md](docs/MOBILE-INBOX.tr.md)) |

Arama örnekleri:

```sh
python3 vesper.py search "mimari kararlar"
python3 vesper.py search --client claude --project "Vesper" "performans"
python3 vesper.py search --json "yerel arama"
```

Bağımsız salt-okunur arama (macOS'ta `search/Search.command` dosyası da bunu çalıştırır):

```sh
python3 search/local_search.py --vault /yol/kasa "sorgu"
```

## Sınırlar

- Notlar ve kararlar kasada durur (`projects/<proje>/` ve `knowledge/`).
- Kaynak kodu ve Git depoları kasa dışında durur (ör. `~/Projects/<uygulama>/`) ve `vesper.py link` ile bağlanır.
- SQLite indeksi, kanca kuyrukları ve önbellekler yalnızca `--state` klasöründe tutulur.

Top-K bağlam araması kaynak dosyaları SHA-256 ile doğrular, `public`, `internal` ve `private` görünürlüğünü uygular, gizli verileri filtreler ve kaldırma sırasında kullanıcı notlarına dokunmaz.

## Lisans

[MIT](LICENSE). [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) temel alınarak geliştirildi.
