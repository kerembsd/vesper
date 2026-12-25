<p align="center"><img src="assets/vesper-banner.svg" alt="Vesper — Local Markdown memory for Claude Code, Codex, and Antigravity" width="100%"></p>

<p align="center"><strong>English</strong> &middot; <a href="README.tr.md">Türkçe</a> &nbsp;|&nbsp; Python 3.11+ stdlib &nbsp;|&nbsp; Zero dependencies &nbsp;|&nbsp; <a href="LICENSE">MIT License</a></p>

Vesper gives Claude Code, Codex, and Antigravity a **local, private memory** built on plain Markdown files. Your notes stay in your own Obsidian vault, readable and editable by you at any time — no cloud account, no lock-in, and nothing leaves your machine unless you explicitly choose it.

## Why You Will Like Vesper

- **Your notes stay yours** — Markdown is the single source of truth. Uninstalling Vesper leaves every personal note untouched.
- **Memory that persists across chats** — your preferences, active threads, decisions, and learnings carry forward from one conversation to the next.
- **Clear privacy boundary** — the SQLite index, caches, and runtime state stay outside your vault in a separate `--state` folder.
- **Natural workflow** — write notes in English, Turkish, or any language. Built-in English and Turkish stemming helps you find things naturally.

## Quick Start (With Your Agent)

You do not need to memorize terminal commands to set up Vesper.

1. **Create or open a folder** for your vault (for example, an empty Obsidian folder).
2. **Send this link to your agent** (Claude Code, Codex, or Antigravity):
   > `https://github.com/kerembsd/vesper` — *Install Vesper into this folder.*
3. **Complete the short onboarding:** your agent will install Vesper, ask a few quick questions to learn how you work, and walk you through optional features.
4. **Verify it works:** open a **new chat** in the same folder and ask:
   > *"Who am I?"*

If the agent answers using what you just shared, your memory is live.

<details>
<summary><strong>For agents installing Vesper (4-step protocol)</strong></summary>

When a user asks you to install Vesper from this repository into a target vault folder:

1. **Install outside-in:** Clone or download this repository **outside** the target vault (for example, a temp folder or `~/Projects/vesper`). Run `python3 -B install.py --vault <target-vault> --state <outside-state>` and then `(cd <target-vault> && python3 vesper.py sync --passages)`. Never ask the user to run Python commands themselves.
2. **Calibrate immediately:** Right after installation, because `memory/Core.md` is blank, ask 4–5 brief questions in the user's language (preferred name/language and main focus, rejection criteria, tone/quality anchors, known blind spots, and expectations from a thinking partner). Save the answers to `memory/Core.md` and run `python3 vesper.py sync`.
3. **Offer optional features:** Present the optional features below in plain language and enable only the ones the user chooses:
   - *Core:* **iPhone Mobile Inbox**, **Chat Memory Import** (`/vesper-import`), **Secret Filter**, and **External Code Repo Linking**.
   - *Advanced:* **Jev / Laya Advisor**, **Note Language**, **Person Template**, and **Session / Context Tuning** (`parallel_sessions`, `context_dedupe`, `context_fill`, `chat_trace`).
4. **Verify in a new chat:** Once saved and synced, explicitly ask the user to open a **new chat** and ask **"Who am I?"** (in their language) to confirm memory works across sessions.

</details>

## Everyday Use (No Terminal Needed)

Once installed, simply type `/` in your agent or ask in plain language. Your agent runs Vesper behind the scenes.

| Slash command | What it does | Natural-language examples |
|---|---|---|
| `/vesper` | Search your vault, take/update notes, manage tasks, save session outcomes | *"Remember this decision"*, *"Search my vault for…"*, *"Add a task"* |
| `/vesper-doctor` | Check if indexing, hooks, and vault health are working properly | *"Is my vault healthy?"*, *"Why aren't my hooks running?"* |
| `/vesper-audit` | Read-only check comparing stored memory against actual sources | *"Audit my memory"*, *"Check if this note is outdated"* |
| `/vesper-import` | Bring what ChatGPT, Claude, or Gemini already knows about you into Vesper | *"Import my memory from ChatGPT"* |

## Optional Features

All optional features are **off by default**. You can ask your agent to turn any of them on during setup or later.

### Core options
- **iPhone Mobile Inbox** — capture notes or voice dictation offline on iPhone via iCloud Drive; when your Mac wakes up, Vesper imports them automatically with no server or API cost. See [docs/MOBILE-INBOX.md](docs/MOBILE-INBOX.md).
- **Chat Memory Import (`/vesper-import`)** — guided Q&A rounds that transfer what ChatGPT, Claude, or Gemini already know about you into Vesper.
- **Secret Filter** — detects and masks (or blocks) sensitive data such as API keys and passwords when writing notes.
- **External Code Repo Linking** — keep source code outside your vault and connect repos so your agent shares decisions and context across both.

### Advanced options
- **Jev / Laya Advisor** — optional remote (or local Laya) advisor for context ranking and source verification. Off by default; zero overhead when off.
- **Note Language** — tell Vesper the primary language of your vault so empty local searches suggest translating topic words.
- **Person Template** — adds a ready-made `templates/person.md` template for keeping notes about people.
- **Session / Context Tuning** — fine-tune `parallel_sessions` (parallel session notices), `context_dedupe` (avoid repeating context in the same session), `context_fill` (context budget warnings), and `chat_trace` (opt-in short conversation checkpoints, never full transcripts).

## What Your Vault Looks Like

```text
my-vault/
├── AGENTS.md      # Agent instructions
├── CLAUDE.md      # Claude Code entry instructions
├── vesper.py      # Vault CLI launcher (used by agents & advanced users)
└── memory/
    ├── Core.md    # Who you are and how you like to work
    ├── Rules.md   # Shared rules loaded each session
    ├── Session.md # Current session handoff card
    ├── Threads.md # Active and closed topics
    └── Journal.md # Shared observations and open questions
```

- Notes, decisions, and daily summaries live in `notes/`, `knowledge/`, and `daily/`.
- Runtime files and slash skills live in `.claude/scripts/vesper/` and `.agents/skills/`.
- Source code and Git repositories stay outside the vault and connect via linking.
- Uninstalling Vesper never deletes your personal notes.

## Privacy & Boundaries

- **Markdown stays local:** no account, telemetry, or hidden cloud sync.
- **Strict `--state` separation:** the SQLite index, caches, and logs live outside your vault.
- **Visibility & trust gates:** every record respects `public`, `internal`, and `private` visibility, SHA-256 verification, and secret filtering. Personal Mobile Inbox notes default to `remote_allowed: false`.

<details>
<summary><strong>Advanced / Manual CLI Reference</strong></summary>

Requires Python 3.11+. Run commands from the vault root unless stated otherwise. Interactive terminals print compact text (`NO_COLOR` respected); pipes and `--json` output JSON.

### Install & uninstall

```sh
# Preview what will be written (changes nothing)
python3 -B install.py --vault /path/to/vault --state /path/to/state --plan

# Install into the vault
python3 -B install.py --vault /path/to/vault --state /path/to/state

# Build the search index and passage cache
(cd /path/to/vault && python3 vesper.py sync --passages)

# Uninstall without touching user notes
python3 -B install.py --vault /path/to/vault --state /path/to/state --uninstall
```

### Everyday CLI commands

| Command | Purpose |
|---|---|
| `python3 vesper.py` (`doctor`, `health`) | Health summary (`--verbose` for details, `--json` for scripts) |
| `python3 vesper.py search [query]` | Offline, read-only local search |
| `python3 vesper.py sync [--search] [--passages]` | Sync Markdown notes (`--search` / `--passages` warm indexes) |
| `python3 vesper.py context --harness <client> "..."` | Source-backed context lookup (`--no-sync` skips indexing) |
| `python3 vesper.py note-read / note-edit / note-create` | SHA-256 conflict-protected note access |
| `python3 vesper.py receipt ...` | Record an idempotent, source-linked session outcome |
| `python3 vesper.py companion-compact` | Archive older `Session.md` and `Threads.md` entries into `memory/Archive/` |
| `python3 vesper.py link / unlink / status` | Connect external code repositories via Gate |
| `python3 vesper.py recap --human` | Daily summary (`--days N` for longer ranges) |
| `python3 vesper.py learn --review` | Review pending learnings |
| `python3 vesper.py preferences ...` | Configure `secret_filter`, `--note-language`, `--person-template`, `--parallel-sessions`, `--context-dedupe`, `--context-fill` |
| `python3 vesper.py jev status` | Optional Jev / Laya advisor (off by default) |
| `python3 vesper.py mobile-inbox <action>` | Opt-in offline iCloud Drive inbox ([docs/MOBILE-INBOX.md](docs/MOBILE-INBOX.md)) |

Standalone read-only search:

```sh
python3 search/local_search.py --vault /path/to/vault "query"
```

</details>

## License

[MIT](LICENSE). Originally derived from [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0).
