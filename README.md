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
  Memory      within limits  (Session 1,841/3,000 · Threads 2,124/8,000)
  Context     turn · 5,000 chars · secret filter on
  Jev         off (optional)
```

---

## Principles

- **Invisible engine, sharp surface:** No update nag banners, no diagnostic walls when healthy, zero emojis, zero clutter, and zero `.pyc` files inside your vault. Fast local hooks (~66–80 ms per turn).
- **Source-backed memory:** Retrieval reads directly from your Markdown notes, verifies Top-K matches with SHA-256, respects note visibility (`public` / `internal` / `private`), and records verifiable session receipts.
- **High-signal local retrieval:** Morphology-aware stemming (English and Turkish), body-based passage IDF, link-density demotion, and bullet-list-aware windowing — zero vault-specific rules.
- **Clean architecture:** All 71 Python files in `vesper/` form a strict DAG (zero circular imports).

---

## Quickstart

Requires **Python 3.11+** (standard library only, no `pip install`).

```sh
# 1. Preview installation (writes nothing)
python3 -B install.py --vault /path/to/vault --state /path/to/state --plan

# 2. Install into your vault
python3 -B install.py --vault /path/to/vault --state /path/to/state

# 3. Build the initial index and passage cache
(cd /path/to/vault && python3 vesper.py sync --passages)
```

### Fresh Vault Layout

Everything visible in Obsidian is clean, English, and emoji-free:

```text
my-vault/
├── AGENTS.md      # Agent instructions
├── CLAUDE.md      # Claude Code entry instructions
├── vesper.py      # Vault CLI launcher
└── memory/
    ├── Core.md    # Identity and lasting preferences
    ├── Rules.md   # Cross-cutting rules loaded every session
    ├── Session.md # Active session handoff card (limit 3,000 chars)
    ├── Threads.md # Active and closed threads (limit 8,000 chars)
    └── Journal.md # Shared observations and open questions
```

Runtime scripts and managed skills live in hidden folders: `.agents/skills/{vesper, vesper-doctor, vesper-audit, vesper-import}/SKILL.md` and `.claude/scripts/vesper/`. The person template (`templates/person.md`) is optional and off by default; opt in with `python3 vesper.py preferences --person-template seed`.

### Language

Vesper follows one clean rule so you never have to fight language bleed or waste context tokens:

- **English core, bilingual triggers:** Code, hidden configuration (`.vesper-*`), managed skill bodies (`skills/*.md`), and starter memory files are written in clean English — saving ~30–38% tokens per skill load — with bilingual EN+TR skill triggers.
- **Agent conversation & notes:** Your AI agent (Claude Code, Codex, or Antigravity) automatically speaks and writes your notes and `memory/*.md` headings in your conversation language (e.g., Turkish), keeping local retrieval accurate without language bleed.
- **CLI output:** `doctor` (compact and `--verbose`), `sync`, `search`, `preferences`, and `companion-compact` automatically adapt to your OS locale (`en` by default, `tr` on Turkish locales) and can be overridden anytime with `VESPER_LANG=en` or `VESPER_LANG=tr`.
- **Cross-language notes (optional):** If your notes are in a different language than the one you chat in, set `python3 vesper.py preferences --note-language <code>` (e.g. `en`) so empty searches retry with translated terms.

All machine-readable `--json` contracts are always in English.

### Uninstall

Removes Vesper files cleanly while preserving all of your notes:

```sh
python3 -B install.py --vault /path/to/vault --state /path/to/state --uninstall
```

---

## Core Commands

Run from your installed vault root. Interactive terminals display compact, minimal formatting (respecting `NO_COLOR`); pipes and `--json` return stable machine-readable JSON.

| Command | Purpose |
|---|---|
| `python3 vesper.py` *(or `doctor`, `health`)* | Compact single-screen health card (`--verbose` for full details, `--json` for automation) |
| `python3 vesper.py search [query]` | Offline, read-only local search (interactive `search ›` REPL when run without a query) |
| `python3 vesper.py sync [--passages]` | Sync Markdown notes into SQLite and optionally warm the passage cache |
| `python3 vesper.py context --harness <client> "..."` | Agent-facing source-backed context retrieval (`--no-sync` for read-only speed) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 conflict-protected note operations with write-log tracking |
| `python3 vesper.py receipt ...` | Idempotent, source-linked session outcome record |
| `python3 vesper.py companion-compact` | Archive older `Session.md` / `Threads.md` entries verbatim into `memory/Archive/` |
| `python3 vesper.py link / unlink / status` | Bridge external code repositories (e.g. `~/Projects/<app>`) to your vault *(Turkish aliases: `bagla` / `ayir` / `durum`)* |
| `python3 vesper.py jev status` | Optional external Jev advisor (off by default; 0 ms overhead when off) |

Search examples:

```sh
python3 vesper.py search "architecture decisions"
python3 vesper.py search --client claude --limit 5 --project "Vesper" "latency"
python3 vesper.py search --json "local retrieval"
```

Standalone read-only launcher (also powers double-click `search/Search.command` on macOS):

```sh
python3 search/local_search.py --vault /path/to/vault "query"
```

---

## Vault & Project Boundary

- **Notes & decisions** stay inside your Obsidian vault (`<vault>/`), with project notes under `projects/<project>/` and lasting concepts under `knowledge/`.
- **Application code & Git repositories** stay outside the vault (e.g. `~/Projects/<project>/`) and connect through `vesper.py link`.
- **SQLite index, hook queues, and `pycache`** live strictly in the external `--state` directory.

---

## Repository Layout

```text
vesper/
├── LICENSE
├── README.md
├── README.tr.md
├── VERSION        # Release stamp (1.0.0)
├── install.py     # Installer, preview (--plan), and uninstall
├── search/
│   ├── Search.command
│   └── local_search.py
├── skills/
│   ├── vesper.md
│   ├── vesper-doctor.md
│   ├── vesper-audit.md
│   └── vesper-import.md
├── vesper/        # Stdlib-only Python package (71 files, strict DAG)
└── tests/         # Unit, lifecycle, retrieval, security, and concurrency tests
```

## License

[MIT](LICENSE) — independently built from [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0) with all upstream updaters removed.
