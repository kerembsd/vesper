# Vesper

**English** | [Türkçe](README.tr.md)

**Quiet, fast, local-first second brain for Claude Code, Codex, and Antigravity.**

Your notes stay in your own Obsidian vault as plain Markdown. The SQLite index, `.pyc` cache, and runtime state live completely outside the vault in a dedicated `state` directory — keeping your vault clean, portable, and clutter-free. Zero third-party dependencies (Python 3.11+ standard library only), zero telemetry, and zero external network calls during local operation.

```text
Vesper · 1.0.0
● All good

  Vault       my-vault
  Clients     Claude Code · Codex · Antigravity  (3/3 active)
  Index       32 notes · 904 KB · up to date
  Memory      within limits  (Last-Session 1,841/3,000 · Threads 2,124/8,000)
  Context     turn · 5,000 chars · secret filter on
  Jev         off (optional)
```

---

## Principles

- **Invisible engine, sharp surface:** No update nag banners, no diagnostic walls when healthy, and zero `.pyc` files inside your vault. Fast local hooks (~66–80 ms per turn).
- **Source-backed memory:** Retrieval reads directly from your Markdown notes, verifies Top-K matches with SHA-256, respects note visibility (`public` / `internal` / `private`), and records verifiable session receipts.
- **High-signal local retrieval:** Morphology-aware stemming (English and Turkish), body-based passage IDF, link-density demotion, and bullet-list-aware windowing — zero vault-specific rules.
- **Clean architecture:** All 71 Python files in `beyin/` form a strict DAG (zero circular imports).

---

## Quickstart

Requires **Python 3.11+** (standard library only, no `pip install`).

```sh
# 1. Preview installation (writes nothing)
python3 -B kur.py --vault /path/to/vault --state /path/to/state --plan

# 2. Install into your vault
python3 -B kur.py --vault /path/to/vault --state /path/to/state

# 3. Build the initial index and passage cache
(cd /path/to/vault && python3 beyin.py sync --passages)
```

### Language

You do **not** need any extra setup to use Vesper in your own language:

- **Agent conversation:** Your AI agent (Claude Code, Codex, or Antigravity) automatically communicates in whichever language you write to it and remembers your language preference in `Core.md`.
- **CLI output:** The health card, sync summary, and search CLI automatically follow your OS locale (`en` by default, `tr` on Turkish locales) and can be overridden anytime with `VESPER_LANG=en` or `VESPER_LANG=tr`.
- **Cross-language notes (optional):** If your notes are in a different language than the one you chat in, you can optionally set `python3 beyin.py preferences --note-language <code>` (e.g. `en`) so empty searches retry with translated terms.

> **Note:** Managed skill instructions (`beceriler/`), starter companion templates, and verbose diagnostic details (`--verbose`) are currently authored in Turkish, while all machine-readable `--json` contracts are in English. Frontier models read the managed skills seamlessly regardless of your conversation language.

### Uninstall

Removes Vesper files cleanly while preserving all of your notes:

```sh
python3 -B kur.py --vault /path/to/vault --state /path/to/state --uninstall
```

---

## Core Commands

Run from your installed vault root. Interactive terminals display compact, minimal formatting (respecting `NO_COLOR`); pipes and `--json` return stable machine-readable JSON.

| Command | Purpose |
|---|---|
| `python3 beyin.py` *(or `doctor`, `health`)* | Compact single-screen health card (`--verbose` for full details, `--json` for automation) |
| `python3 beyin.py search [query]` | Offline, read-only local search (interactive `search ›` REPL when run without a query) |
| `python3 beyin.py sync [--passages]` | Sync Markdown notes into SQLite and optionally warm the passage cache |
| `python3 beyin.py context --harness <client> "..."` | Agent-facing source-backed context retrieval (`--no-sync` for read-only speed) |
| `python3 beyin.py note-read / note-edit / note-create` | SHA-256 conflict-protected note operations with write-log tracking |
| `python3 beyin.py receipt ...` | Idempotent, source-linked session outcome record |
| `python3 beyin.py companion-compact` | Archive older `Last-Session.md` / `Threads.md` entries verbatim without deleting text |
| `python3 beyin.py bagla / ayir / durum` | Bridge external code repositories (e.g. `~/Projects/<app>`) to your vault |
| `python3 beyin.py jev status` | Optional external Jev advisor (off by default; 0 ms overhead when off) |

Search examples:

```sh
python3 beyin.py search "architecture decisions"
python3 beyin.py search --client claude --limit 5 --project "Vesper" "latency"
python3 beyin.py search --json "local retrieval"
```

Standalone read-only launcher (also powers double-click `arama/Arama.command` on macOS):

```sh
python3 arama/local_search.py --vault /path/to/vault "query"
```

---

## Vault & Project Boundary

- **Notes & decisions** stay inside your Obsidian vault (`<vault>/`).
- **Application code & Git repositories** stay outside the vault (e.g. `~/Projects/<project>/`) and connect through `beyin.py bagla`.
- **SQLite index, hook queues, and `pycache`** live strictly in the external `--state` directory.

---

## Repository Layout

```text
vesper/
├── kur.py         # Installer, preview (--plan), and uninstall
├── VERSION        # Release stamp (1.0.0)
├── beyin/         # Stdlib-only Python package (71 modules, zero cycles)
├── beceriler/     # 4 managed agent skills (beyin, beyin-doktor, beyin-kontrol, veri-cek)
└── arama/         # Standalone read-only search launcher & macOS Arama.command
```

## License

[MIT](LICENSE) — independently built from [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) with all upstream updaters removed.
