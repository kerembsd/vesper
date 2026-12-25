# Vesper

[English](README.md) | **Türkçe**

**Claude Code, Codex ve Antigravity için sessiz ve yerel-öncelikli hafıza.**

Notların Obsidian kasanda düz Markdown olarak kalır. SQLite indeksi, önbellekler ve çalışma durumu kasa dışındaki ayrı `state` klasöründe tutulur; yalnızca Python 3.11+ standart kütüphanesiyle çalışır, üçüncü parti bağımlılık, telemetri veya dış ağ çağrısı yoktur.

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

## Neden Vesper

- **Notların sende kalır.** Diskte düz Markdown; kasa içinde gizli veritabanı veya `.pyc` kalabalığı yok. Kaldırma işlemi yalnızca Vesper dosyalarını siler, notlarına dokunmaz.
- **Hissettirmeyecek kadar hızlı.** Yerel kancalar tur başına ~66–80 ms sürer. Her şey yolundayken sağlık durumu tek ekrana sığar.
- **Doğrulanabilir hafıza.** Bağlam doğrudan notlarından okunur, eşleşmeler SHA-256 ile doğrulanır, görünürlük sınırları (`public`, `internal`, `private`) korunur ve kaynak bağlantılı oturum kayıtları (receipt) tutulur.
- **Tek sade yüzey, her dilde not.** Sistem komutları, şemalar ve başlangıç dosyaları İngilizce ve sadedir. Notların ve sohbetlerin konuştuğun dili takip eder; Türkçe ve İngilizce ek/kök duyarlı arama yerleşiktir.

---

## Hızlı Başlangıç

Gereksinim: **Python 3.11+**. `pip install` gerekmez.

```sh
# 1. Yapılacak kurulumu önizle (hiçbir dosya yazmaz)
python3 -B install.py --vault /yol/kasa --state /yol/state --plan

# 2. Kasaya kur
python3 -B install.py --vault /yol/kasa --state /yol/state

# 3. Arama indeksini ve pasaj önbelleğini oluştur
(cd /yol/kasa && python3 vesper.py sync --passages)
```

---

## Kasa Düzeni

Obsidian'da görünen her şey sade ve okunabilirdir:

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

Çıktılar ve günlük notlar düz `knowledge/` ve `daily/` klasörlerinde durur. Çalışma betikleri ve yönetilen beceriler gizli klasörlerde tutulur: `.claude/scripts/vesper/` ve `.agents/skills/{vesper, vesper-doctor, vesper-audit, vesper-import}/SKILL.md`.

İsteğe bağlı ayarlar:

- `python3 vesper.py preferences --person-template seed` — isteğe bağlı `templates/person.md` şablonunu ekler.
- `python3 vesper.py preferences --note-language <kod>` — sohbet dilinle not dilin farklıysa (ör. `en`) boş aramaları çeviriyle yeniden dener.

---

## Temel Komutlar

Kurulu kasa kökünden çalıştırılır. Etkileşimli terminallerde sade metin (`NO_COLOR` destekli), boru/otomasyon veya `--json` ile kararlı JSON döner.

| Komut | Ne yapar |
|---|---|
| `python3 vesper.py` *(veya `doctor`, `health`)* | Tek ekranlık sağlık kartı (ayrıntı için `--verbose`, otomasyon için `--json`) |
| `python3 vesper.py search [sorgu]` | Çevrimdışı, salt-okunur yerel arama (sorgusuz etkileşimli istem açar) |
| `python3 vesper.py sync [--passages]` | Markdown notlarını SQLite indeksine eşitler; isteğe bağlı pasaj önbelleğini ısıtır |
| `python3 vesper.py context --harness <istemci> "..."` | Ajan için kaynak bağlantılı bağlam çeker (`--no-sync` indekslemeyi atlar) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 çakışma korumalı ve yazım kayıtlı not işlemleri |
| `python3 vesper.py receipt ...` | Tekrarlanabilir (idempotent), kaynak bağlantılı oturum çıktısı kaydeder |
| `python3 vesper.py companion-compact` | Eski `Session.md` / `Threads.md` kayıtlarını `memory/Archive/` altına taşır |
| `python3 vesper.py link / unlink / status` | Dış kod depolarını Gate üzerinden bağlar (`gate setup` kancaları kurar) |
| `python3 vesper.py recap --human` | Sade günlük özet (daha uzun aralık için `--days N`) |
| `python3 vesper.py learn --review` | Bekleyen öğrenimleri inceler (`--json` veya `--human`) |
| `python3 vesper.py jev status` | İsteğe bağlı harici Jev danışmanı (varsayılan kapalı, kapalıyken 0 ms yük) |

Arama örnekleri:

```sh
python3 vesper.py search "mimari kararlar"
python3 vesper.py search --client claude --limit 5 --project "Vesper" "performans"
python3 vesper.py search --json "yerel arama"
```

Bağımsız salt-okunur arama (macOS'ta `search/Search.command` dosyası da bunu çalıştırır):

```sh
python3 search/local_search.py --vault /yol/kasa "sorgu"
```

---

## Projeler ve Kod Sınırı

- **Notlar ve kararlar** Obsidian kasanda (`projects/<proje>/` ve `knowledge/`) durur.
- **Kaynak kodu ve Git depoları** kasa dışında (`~/Projects/<uygulama>/`) durur ve `vesper.py link` ile bağlanır.
- **SQLite indeksi, kanca kuyrukları ve önbellekler** yalnızca harici `--state` klasöründe tutulur.

---

## Kaldırma

Tüm notlarını koruyarak yalnızca Vesper dosyalarını kaldırır:

```sh
python3 -B install.py --vault /yol/kasa --state /yol/state --uninstall
```

---

## Lisans

[MIT](LICENSE) — [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) temel alınarak bağımsızlaştırılmıştır.
