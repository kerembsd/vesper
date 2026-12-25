<p align="center"><img src="assets/vesper-banner.svg" alt="Vesper — Claude Code, Codex ve Antigravity için yerel Markdown hafızası" width="100%"></p>

<p align="center">
  <a href="README.md">English</a> &middot; <strong>Türkçe</strong>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="INSTALL.md">Kurulum</a> &middot;
  <a href="BENCHMARKS.md">Ölçümler</a> &middot;
  <a href="docs/MOBILE-INBOX.tr.md">Mobile Inbox</a> &middot;
  <a href="https://github.com/kerembsd/vesper/releases">Sürümler</a>
</p>

Vesper, **Claude Code**, **Codex** ve **Antigravity** için düz Markdown dosyaları üzerine kurulu sade, yerel öncelikli bir hafızadır. Notların kendi Obsidian kasanda kalır, SQLite indeksi kasa dışında tutulur ve Vesper'i kaldırdığında kişisel dosyalarına dokunulmaz.

---

## Kurulum

Hedef kasa klasörünü Claude Code, Codex veya Antigravity içinde aç ve şu mesajı gönder:

> `https://github.com/kerembsd/vesper` — *Bu klasöre Vesper'i kur.*

Ajanın [INSTALL.md](INSTALL.md) protokolünü izler: resmi sürüm ZIP paketini ve SHA-256 özetini doğrular, `--plan` ile önizleme yapar, kurulum ve `sync --passages` çalıştırır, 3–5 isteğe bağlı tanışma sorusu sorar ve **yeni bir sohbette** *"Ben kimim ve benim hakkımda neleri hatırlıyorsun?"* sorusuyla kaynak göstererek doğrulatır.

**Python 3.11+** gerektirir. Sıfır harici paket. Otomatik güncelleyici yoktur.

---

## Demo

<p align="center"><img src="assets/demo-memory.gif" alt="Gerçek CLI demosu: tercihlerin memory/Core.md dosyasına kaydedilmesi, yerel indekslenmesi ve yeni sohbette kaynak gösterilerek hatırlanması" width="100%"></p>

*Geçici bir kasada çevrimdışı yakalanmış gerçek CLI çıktıları — uydurma AI yanıtı yoktur.*

### Mobile Inbox *(isteğe bağlı, çevrimdışı simülasyon)*

<p align="center"><img src="assets/demo-mobile-inbox.gif" alt="Mobile Inbox çevrimdışı simülasyonu: yerel UTF-8 JSON kaydının aktarılması ve yerel indeks doğrulaması" width="100%"></p>

*Yerel geçici klasörle yapılan çevrimdışı simülasyondur. Gerçek iPhone Kestirmeler + iCloud Drive eşitleme zamanlaması CI'da henüz doğrulanmadı; bkz. [docs/MOBILE-INBOX.tr.md](docs/MOBILE-INBOX.tr.md).*

---

## Mimari

<p align="center"><img src="assets/vesper-architecture.svg" alt="Vesper mimari şeması: AI ajanları ve isteğe bağlı iPhone Mobile Inbox → yerel Markdown notları → kasa dışı SQLite indeks → ilgili bağlam → yeni sohbet" width="100%"></p>

---

## Özellikler

| Özellik | Durum | Özet |
|---|---|---|
| **Kalıcı Markdown hafızası** | Temel | Düz UTF-8 dosyaları (`memory/Core.md`, `Rules.md`, `Session.md`, `Threads.md`, `Journal.md`, `notes/`) tek gerçek kaynaktır |
| **Üç istemci uyumu** | Temel | Claude Code, Codex ve Antigravity ile hook, `AGENTS.md` ve `CLAUDE.md` üzerinden çalışır |
| **Otomatik bağlam ve hook** | Temel | İstemci hook onayından sonra oturum başlangıcında kaynak bağlantılı bağlam sağlar |
| **Yerel arama ve çekimserlik** | Temel | SQLite FTS5 + EN/TR kök eşleştirme; eşleşen not yoksa sahte sonuç yerine boş döner |
| **Görev, not ve receipt** | Temel | SHA-256 çakışma korumalı `note-read` / `note-edit` / `note-create` ve idempotent receipt kayıtları |
| **Kişiselleştirme** | Temel | Kısa ve isteğe bağlı ilk tanışma soruları `memory/Core.md`'ye yazılır; mevcut hafızayı ezmez |
| **Gizlilik ve görünürlük kapıları** | Temel | `public` / `internal` / `private` filtreleme, kasa dışı `--state` ve SHA-256 doğrulama |
| **Deterministik UTC tarihler** | Temel | Çalışma zamanı tarafından üretilen `YYYY-MM-DDTHH:MM:SSZ` zaman damgaları |
| **Slash becerileri (`/`)** | Temel | `/vesper`, `/vesper-doctor`, `/vesper-audit`, `/vesper-import` |
| **Gizli Veri Filtresi** | Opsiyonel (kapalı) | Not yazılırken API anahtarı ve şifreleri maskeler veya engeller (`preferences --secret-filter on`) |
| **Chat Memory Import** | Opsiyonel | `/vesper-import` ile ChatGPT, Claude veya Gemini'deki bağlamını rehberli soru-cevapla aktarır |
| **Dış kod deposu bağlama** | Opsiyonel (kapalı) | Kaynak kodu kasa dışında tutar, bağlamı `vesper.py link` ile bağlar |
| **Jev / Laya danışmanı** | Opsiyonel (kapalı) | İsteğe bağlı sıralama ve kaynak doğrulama danışmanı; kapalıyken sıfır yük |
| **iPhone Mobile Inbox** | Opsiyonel (kapalı) | Çevrimdışı öncelikli iCloud Drive JSON aktarımı + macOS `launchd` ([rehber](docs/MOBILE-INBOX.tr.md)) |

---

## Günlük Kullanım

Kurulumdan sonra ajanında `/` yazarak veya doğrudan günlük dille konuşarak kullanabilirsin:

| Komut (`/`) | Ne işe yarar? | Örnekler |
|---|---|---|
| `/vesper` | Kasada arama yapar, not/görev yönetir, oturum çıktısı kaydeder | *"Bu kararı not al"*, *"Kasada … ara"* |
| `/vesper-doctor` | İndeks, hook ve kasa sağlığını kontrol eder | *"Kasa sağlıklı mı?"*, *"Hook'lar neden çalışmıyor?"* |
| `/vesper-audit` | Hafızadaki kayıtları kaynak dosyalarla salt-okunur karşılaştırır | *"Hafızayı denetle"*, *"Bu not güncel mi?"* |
| `/vesper-import` | ChatGPT, Claude veya Gemini'nin seni tanıdığı bilgileri aktarır | *"ChatGPT'deki hafızamı aktar"* |

---

## Ölçümler

<p align="center"><img src="assets/vesper-benchmarks.svg" alt="Gerçek çevrimdışı ölçüm grafiği: arama, bağlam ve sync gecikmesi, doğruluk ve çekimserlik, Mobile Inbox maliyetleri" width="100%"></p>

**Apple M5 · macOS 27.3.1 · Python 3.15.3 · commit `d9fd30c`** üzerinde ölçüldü. Tüm süreler tam Python süreç başlatma maliyetini içerir. Ayrıntılı tablolar ve yeniden çalıştırma komutları: [BENCHMARKS.md](BENCHMARKS.md).

---

## Gizlilik ve Sınırlar

- **Vesper yerel saklar:** tüm Markdown notları kasanda, SQLite indeksi ve önbellekler kasa dışındaki `--state` klasöründe tutulur. Telemetri veya açık port yoktur.
- **AI istemci sınırı:** bulut tabanlı bir istemci (Claude Code, Codex veya Antigravity) kullandığında, o istemci kendisine iletilen bağlamı kendi gizlilik ayarlarına göre işleyebilir.
- **Secret Filter isteğe bağlıdır:** varsayılan olarak kapalıdır; otomatik maskeleme için `vesper.py preferences --secret-filter on` ile açabilirsin.
- **Mobile Inbox isteğe bağlıdır:** iCloud Drive'da yalnızca `Vesper/Mobile Inbox` klasörü bulunur. Aktarılan notlar varsayılan olarak `visibility: "internal"` ve `remote_allowed: false` ile işaretlenir.

---

## Belgeler

- [INSTALL.md](INSTALL.md) — Resmi ajan kurulum rehberi, SHA-256 doğrulama, manuel CLI, güncelleme, yedek, kaldırma ve rollback.
- [BENCHMARKS.md](BENCHMARKS.md) — Yeniden üretilebilir gecikme, doğruluk, çekimserlik ve Mobile Inbox ölçümleri.
- [docs/MOBILE-INBOX.tr.md](docs/MOBILE-INBOX.tr.md) — Tam iPhone Kestirmeler kurulum ve aktarım rehberi ([English](docs/MOBILE-INBOX.md)).
- [CHANGELOG.md](CHANGELOG.md) — SemVer politikası ve sürüm notları.
- [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md)

## Lisans

[MIT](LICENSE). [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) temel alınarak geliştirildi.
