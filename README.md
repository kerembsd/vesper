# Vesper

**English** | [Türkçe](README.tr.md)

**A quiet, local-first memory for Claude Code, Codex, and Antigravity.**

Your notes stay in your Obsidian vault as plain Markdown. The SQLite index, caches, and runtime state live outside the vault in a separate `state` directory — powered strictly by Python 3.11+ standard library, with zero third-party dependencies, zero telemetry, and no external network calls.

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

## Why Vesper

- **Your notes stay yours.** Plain Markdown on disk, no lock-in, no hidden database inside your vault, and no `.pyc` clutter. Uninstall removes only Vesper files and never touches your notes.
- **Fast enough to disappear.** Local hooks stay out of your way (~66–80 ms per turn). When everything is healthy, status fits in one quiet screen.
- **Memory you can verify.** Retrieval reads directly from your notes, verifies matches with SHA-256, respects visibility (`public`, `internal`, `private`), and records source-linked receipts.
- **One clean surface, any language.** System commands, schemas, and starter files stay in plain English. Your notes and conversations follow the language you speak, with built-in morphology-aware search for both English and Turkish.

---

## Get Started

Requires **Python 3.11+**. No `pip install` needed.

```sh
# 1. Preview what will be written (changes nothing)
python3 -B install.py --vault /path/to/vault --state /path/to/state --plan

# 2. Install into your vault
python3 -B install.py --vault /path/to/vault --state /path/to/state

# 3. Build the search index and passage cache
(cd /path/to/vault && python3 vesper.py sync --passages)
```

---

## Inside Your Vault

Everything visible in Obsidian is minimal and readable:

```text
my-vault/
├── AGENTS.md      # Agent instructions
├── CLAUDE.md      # Claude Code entry instructions
├── vesper.py      # Vault CLI launcher
└── memory/
    ├── Core.md    # Identity and lasting preferences
    ├── Rules.md   # Cross-cutting rules loaded every session
    ├── Session.md # Current session handoff card (limit 3,000 chars)
    ├── Threads.md # Active and closed threads (limit 8,000 chars)
    └── Journal.md # Shared observations and open questions
```

Synced outcomes and daily notes use flat `knowledge/` and `daily/` folders. Runtime code and managed skills stay tucked inside hidden folders: `.claude/scripts/vesper/` and `.agents/skills/{vesper, vesper-doctor, vesper-audit, vesper-import}/SKILL.md`.

Optional settings:

- `python3 vesper.py preferences --person-template seed` — adds an optional `templates/person.md` template.
- `python3 vesper.py preferences --note-language <code>` — retries empty searches with translated terms when your notes use a different language than your chat (e.g. `en`).

---

## Everyday Commands

Run from your installed vault root. Interactive terminals render compact text (respecting `NO_COLOR`); pipes and `--json` return stable JSON.

| Command | Purpose |
|---|---|
| `python3 vesper.py` *(or `doctor`, `health`)* | Single-screen health card (`--verbose` for details, `--json` for scripts) |
| `python3 vesper.py search [query]` | Offline, read-only local search (opens an interactive prompt without a query) |
| `python3 vesper.py sync [--passages]` | Sync Markdown notes to SQLite and optionally warm the passage cache |
| `python3 vesper.py context --harness <client> "..."` | Retrieve source-backed context for an agent (`--no-sync` skips indexing) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 conflict-protected note access with write-log tracking |
| `python3 vesper.py receipt ...` | Record an idempotent, source-linked session outcome |
| `python3 vesper.py companion-compact` | Archive older `Session.md` / `Threads.md` entries into `memory/Archive/` |
| `python3 vesper.py link / unlink / status` | Connect external code repositories via Gate (`gate setup` configures hooks) |
| `python3 vesper.py recap --human` | Plain-language daily summary (`--days N` for longer ranges) |
| `python3 vesper.py learn --review` | Review pending learnings (`--json` or `--human`) |
| `python3 vesper.py jev status` | Optional external Jev advisor (off by default; 0 ms overhead when off) |

Search examples:

```sh
python3 vesper.py search "architecture decisions"
python3 vesper.py search --client claude --limit 5 --project "Vesper" "latency"
python3 vesper.py search --json "local retrieval"
```

Standalone read-only search (also powers `search/Search.command` on macOS):

```sh
python3 search/local_search.py --vault /path/to/vault "query"
```

---

## Projects & Code

- **Notes and decisions** live in your Obsidian vault (`projects/<project>/` and `knowledge/`).
- **Source code and Git repos** live outside the vault (e.g. `~/Projects/<app>/`) and connect through `vesper.py link`.
- **SQLite index, hook queues, and caches** live strictly in the external `--state` directory.

---

## Uninstall

Removes Vesper files while keeping all of your notes intact:

```sh
python3 -B install.py --vault /path/to/vault --state /path/to/state --uninstall
```

---

## License

[MIT](LICENSE) — originally derived from [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0).
