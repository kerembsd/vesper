# Vesper

**Quiet, fast, local-first second brain for Claude Code, Codex, and Antigravity.**

Your notes stay in your own Obsidian vault as plain Markdown. The SQLite index, `.pyc` cache, and runtime state live completely outside the vault in a dedicated `state` directory — leaving your vault clean, versionable, and free of clutter. Zero third-party dependencies (Python 3.11+ standard library only), zero telemetry, and zero external network calls during local operation.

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

## Principles

- **Invisible engine, sharp surface:** No update nag banners, no diagnostic walls when healthy, and zero `.pyc` files inside your vault. Fast local hooks (~66–80 ms per turn).
- **Source-backed memory:** Retrieval reads from your own Markdown notes, verifies Top-K matches with SHA-256, respects note visibility (`public` / `internal` / `private`), and records verifiable session receipts.
- **Turkish-native retrieval:** Morphology-aware Turkish stemming, closed-class question clitics, body-based passage IDF, link-density demotion, and bullet-list-aware windowing — zero vault-specific rules.
- **Clean architecture:** All 71 modules in `beyin/` form a strict DAG (zero circular imports).

---

## Quickstart

Requires **Python 3.11+** (stdlib only, no `pip install`).

```sh
# 1. Preview installation (writes nothing)
python3 -B kur.py --vault /path/to/vault --state /path/to/state --plan

# 2. Install into your vault
python3 -B kur.py --vault /path/to/vault --state /path/to/state

# 3. Build initial index and passage cache
(cd /path/to/vault && python3 beyin.py sync --passages)
```

Clean uninstall (preserves all your notes):

```sh
python3 -B kur.py --vault /path/to/vault --state /path/to/state --uninstall
```

---

## Core Commands

Run from your installed vault root. Interactive terminals get calm, minimal formatting (respecting `NO_COLOR`); pipes and `--json` return stable machine-readable JSON.

| Command | Purpose |
|---|---|
| `python3 beyin.py` *(or `doctor`, `saglik`)* | Compact single-screen health card (`--verbose` for full details, `--json` for automation) |
| `python3 beyin.py ara [query]` | Offline, read-only local search (interactive `ara ›` REPL without a query) |
| `python3 beyin.py sync [--passages]` | Sync Markdown notes into SQLite and optionally warm the passage cache |
| `python3 beyin.py context --harness <client> "..."` | Agent-facing source-backed context retrieval (`--no-sync` for read-only speed) |
| `python3 beyin.py note-read / note-edit / note-create` | SHA-256 conflict-protected note operations with write-log tracking |
| `python3 beyin.py receipt ...` | Idempotent, source-linked session outcome record |
| `python3 beyin.py companion-compact` | Archive older `Last-Session.md` / `Threads.md` entries verbatim without deleting text |
| `python3 beyin.py bagla / ayir / durum` | Bridge external code repositories (e.g. `~/Projects/<app>`) to your vault |
| `python3 beyin.py jev status` | Optional external Jev advisor (off by default; 0 ms overhead when off) |

Search examples:

```sh
python3 beyin.py ara "mimari kararlar"
python3 beyin.py ara --client claude --limit 5 --project "Vesper" "performans"
python3 beyin.py ara --json "Türkçe arama"
```

Standalone launcher (also powers double-click `arama/Arama.command` on macOS):

```sh
python3 arama/local_search.py --vault /path/to/vault "query"
```

---

## Repository Layout

```text
vesper/
├── kur.py         # Installer, preview (--plan), and uninstall
├── VERSION        # Release stamp (1.0.0)
├── beyin/         # Stdlib-only Python package (71 modules, SCC = 0)
├── beceriler/     # 4 managed agent skills (beyin, beyin-doktor, beyin-kontrol, veri-cek)
└── arama/         # Standalone read-only search launcher & macOS Arama.command
```

## License

[MIT](LICENSE) — independently built from [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) with all upstream updaters removed.
