<p align="center"><img src="assets/vesper-banner.svg" alt="Vesper — Local Markdown memory for Claude Code, Codex, and Antigravity" width="100%"></p>

<p align="center"><strong>English</strong> &middot; <a href="README.tr.md">Türkçe</a> &nbsp;|&nbsp; Python 3.11+ stdlib &nbsp;|&nbsp; Zero dependencies &nbsp;|&nbsp; <a href="LICENSE">MIT License</a></p>

Local Markdown memory for Claude Code, Codex, and Antigravity. Notes stay in your Obsidian vault while the SQLite index, caches, and runtime state live outside the vault in a separate `--state` directory.

## Why Vesper

- **Markdown is the source of truth** — notes stay in your Obsidian vault; uninstall leaves every user note untouched.
- **Strict boundary** — SQLite index, caches, and hook queues live strictly in `--state`, never inside the vault or your code repos.
- **Verified local retrieval** — SHA-256 checked top-K delivery, `public`/`internal`/`private` visibility gates, secret filtering, and built-in English + Turkish stemming.

## Install

Requires Python 3.11+.

```sh
# Preview what will be written (changes nothing)
python3 -B install.py --vault /path/to/vault --state /path/to/state --plan

# Install into the vault
python3 -B install.py --vault /path/to/vault --state /path/to/state

# Build the search index and passage cache
(cd /path/to/vault && python3 vesper.py sync --passages)
```

To uninstall without touching your notes:

```sh
python3 -B install.py --vault /path/to/vault --state /path/to/state --uninstall
```

## Vault layout

```text
my-vault/
├── AGENTS.md      # Agent instructions
├── CLAUDE.md      # Claude Code entry instructions
├── vesper.py      # Vault CLI launcher
└── memory/
    ├── Core.md    # Identity and lasting preferences
    ├── Rules.md   # Cross-cutting rules loaded each session
    ├── Session.md # Current session handoff
    ├── Threads.md # Active and closed threads
    └── Journal.md # Shared observations and open questions
```

- Synced outcomes and daily notes go to flat `knowledge/` and `daily/` folders.
- Runtime code and skills live in `.claude/scripts/vesper/` and `.agents/skills/`.
- Notes can be written in any language, with built-in English and Turkish stemming. System commands, errors, and schemas are always English.
- Set the note language with `python3 vesper.py preferences --note-language <code>`. When a local `context` search returns no results, Vesper suggests translating the topic words and retrying with `--also`. Translation and retry are manual.
- `python3 vesper.py preferences --person-template seed` adds `templates/person.md`.

## Commands

Run from the vault root. Interactive terminals print compact text (respecting `NO_COLOR`); pipes and `--json` output JSON.

| Command | Purpose |
|---|---|
| `python3 vesper.py` (`doctor`, `health`) | Health summary (`--verbose` for details, `--json` for scripts) |
| `python3 vesper.py search [query]` | Offline, read-only local search (interactive prompt without a query) |
| `python3 vesper.py sync [--search] [--passages]` | Sync Markdown notes (`--search` builds search index; `--passages` also warms passages) |
| `python3 vesper.py context --harness <client> "..."` | Source-backed context lookup (`--no-sync` skips indexing) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 conflict-protected note access with write-log tracking |
| `python3 vesper.py receipt ...` | Record an idempotent, source-linked session outcome |
| `python3 vesper.py companion-compact` | Archive older `Session.md` and `Threads.md` entries into `memory/Archive/` |
| `python3 vesper.py link / unlink / status` | Connect external code repositories via Gate (`gate setup` configures hooks) |
| `python3 vesper.py recap --human` | Daily summary (`--days N` for longer ranges) |
| `python3 vesper.py learn --review` | Review pending learnings (`--json` or `--human`) |
| `python3 vesper.py jev status` | Optional Jev advisor (off by default, no overhead when off) |
| `python3 vesper.py mobile-inbox <action>` | Opt-in offline iCloud Drive inbox ([docs/MOBILE-INBOX.md](docs/MOBILE-INBOX.md)) |

Search examples:

```sh
python3 vesper.py search "architecture decisions"
python3 vesper.py search --client claude --project "Vesper" "latency"
python3 vesper.py search --json "local retrieval"
```

Standalone read-only search (also used by `search/Search.command` on macOS):

```sh
python3 search/local_search.py --vault /path/to/vault "query"
```

## Boundaries

- Notes and decisions stay in the vault (`projects/<project>/` and `knowledge/`).
- Source code and Git repositories stay outside the vault (e.g. `~/Projects/<app>/`) and connect through `vesper.py link`.
- The SQLite index, hook queues, and caches live strictly in `--state`.

Top-K retrieval verifies source files with SHA-256, respects `public`, `internal`, and `private` visibility, filters secrets, and leaves all user notes untouched on uninstall.

## License

[MIT](LICENSE). Originally derived from [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0).
