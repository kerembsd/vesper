<p align="center"><img src="assets/vesper-banner.svg" alt="Vesper — Local Markdown memory for Claude Code, Codex, and Antigravity" width="100%"></p>

<p align="center">
  <strong>English</strong> &middot; <a href="README.tr.md">Türkçe</a>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="INSTALL.md">Install</a> &middot;
  <a href="BENCHMARKS.md">Benchmarks</a> &middot;
  <a href="docs/MOBILE-INBOX.md">Mobile Inbox</a> &middot;
  <a href="https://github.com/kerembsd/vesper/releases">Releases</a>
</p>

Vesper gives **Claude Code**, **Codex**, and **Antigravity** a quiet, local-first memory built on plain Markdown files. Your notes stay in your own Obsidian vault, the SQLite index stays outside it, and uninstalling Vesper never touches your personal files.

---

## Install

Open your vault folder in Claude Code, Codex, or Antigravity and send:

> `https://github.com/kerembsd/vesper` — *Install Vesper into this folder.*

Your agent follows [INSTALL.md](INSTALL.md): verifies the official release ZIP and SHA-256 checksum, previews changes with `--plan`, installs Vesper, runs `sync --passages`, asks 3–5 optional personalization questions, and verifies recall in a **new chat** with *"Who am I and what do you remember about me?"*.

Requires **Python 3.11+**. Zero external packages. No auto-updater.

---

## Demo

<p align="center"><img src="assets/demo-memory.gif" alt="Real CLI demo: saving preferences to memory/Core.md, indexing locally, and recalling them with source citation in a new chat" width="100%"></p>

*Real CLI outputs captured offline in a temporary vault — no mocked AI replies.*

### Mobile Inbox *(optional, offline simulation)*

<p align="center"><img src="assets/demo-mobile-inbox.gif" alt="Offline simulation of Mobile Inbox importing a local UTF-8 JSON capture and verifying local-only indexing" width="100%"></p>

*Offline simulation using a local temporary directory. Real iPhone Shortcuts + iCloud Drive sync timing has not been verified in CI yet; see [docs/MOBILE-INBOX.md](docs/MOBILE-INBOX.md).*

---

## Architecture

<p align="center"><img src="assets/vesper-architecture.svg" alt="Vesper architecture diagram showing AI agents and optional iPhone Mobile Inbox flowing into local Markdown notes, outside-vault SQLite index, ranked context, and new chats" width="100%"></p>

---

## Features

| Feature | Status | Summary |
|---|---|---|
| **Persistent Markdown memory** | Core | Plain UTF-8 files (`memory/Core.md`, `Rules.md`, `Session.md`, `Threads.md`, `Journal.md`, `notes/`) as single source of truth |
| **Three-client integration** | Core | Works with Claude Code, Codex, and Antigravity via hooks, `AGENTS.md`, and `CLAUDE.md` |
| **Automatic context & hooks** | Core | Injects source-linked context at session start and across handoffs after client hook approval |
| **Local retrieval & abstention** | Core | SQLite FTS5 + EN/TR stemmer; returns exact note paths and abstains when nothing matches |
| **Tasks, notes & receipts** | Core | SHA-256 conflict-protected `note-read` / `note-edit` / `note-create` and idempotent receipts |
| **Personalization** | Core | Short optional onboarding writes `memory/Core.md` once and never overwrites existing memory |
| **Privacy & visibility gates** | Core | `public` / `internal` / `private` filtering, outside-vault `--state`, and SHA-256 verification |
| **Deterministic UTC dates** | Core | Runtime-owned `YYYY-MM-DDTHH:MM:SSZ` timestamps |
| **Slash skills** | Core | `/vesper`, `/vesper-doctor`, `/vesper-audit`, `/vesper-import` |
| **Secret Filter** | Optional (off) | Masks or blocks API keys and passwords on note writes (`preferences --secret-filter on`) |
| **Chat Memory Import** | Optional | Guided Q&A rounds via `/vesper-import` for ChatGPT, Claude, or Gemini |
| **External repo linking** | Optional (off) | Keep code repos outside the vault and link context via `vesper.py link` |
| **Jev / Laya advisor** | Optional (off) | Optional ranking/verification advisor; zero overhead when off |
| **iPhone Mobile Inbox** | Optional (off) | Offline-first iCloud Drive JSON captures + macOS `launchd` scheduler ([guide](docs/MOBILE-INBOX.md)) |

---

## Everyday Use

Once installed, type `/` in your agent or ask in plain language:

| Slash command | What it does | Examples |
|---|---|---|
| `/vesper` | Search your vault, take/update notes, manage tasks, save session outcomes | *"Remember this decision"*, *"Search my vault for…"* |
| `/vesper-doctor` | Check indexing, hooks, and vault health | *"Is my vault healthy?"*, *"Why aren't my hooks running?"* |
| `/vesper-audit` | Read-only check comparing stored memory against source files | *"Audit my memory"*, *"Check if this note is outdated"* |
| `/vesper-import` | Transfer what ChatGPT, Claude, or Gemini know about you | *"Import my memory from ChatGPT"* |

---

## Benchmarks

<p align="center"><img src="assets/vesper-benchmarks.svg" alt="Real offline benchmark chart showing search, context, and sync latency, accuracy and abstention, and Mobile Inbox timings" width="100%"></p>

Measured on **Apple M5 · macOS 27.3.1 · Python 3.15.3 · commit `d9fd30c`**. All timings include full Python subprocess startup against offline temporary vaults. Full tables and reproducible commands: [BENCHMARKS.md](BENCHMARKS.md).

---

## Privacy & Boundaries

- **Vesper stores locally:** all Markdown notes stay in your vault; the SQLite index, caches, and logs stay outside it in `--state`. Vesper sends no telemetry and opens no listening ports.
- **AI client boundary:** when you use a cloud AI client (Claude Code, Codex, or Antigravity), that client processes the context returned to it under your client's own privacy settings.
- **Secret Filter is optional:** off by default; enable it with `vesper.py preferences --secret-filter on` for automatic masking.
- **Mobile Inbox is opt-in:** only the `Vesper/Mobile Inbox` folder lives in iCloud Drive. Imported notes default to `visibility: "internal"` and `remote_allowed: false`.

---

## Documentation

- [INSTALL.md](INSTALL.md) — Official agent install guide, SHA-256 verification, manual CLI, upgrades, backup, uninstall, and rollback.
- [BENCHMARKS.md](BENCHMARKS.md) — Reproducible latency, accuracy, abstention, and Mobile Inbox benchmarks.
- [docs/MOBILE-INBOX.md](docs/MOBILE-INBOX.md) — iPhone Shortcuts setup and offline ingestion guide ([Türkçe](docs/MOBILE-INBOX.tr.md)).
- [CHANGELOG.md](CHANGELOG.md) — SemVer policy and release notes.
- [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md)

## License

[MIT](LICENSE). Originally derived from [Avenox Beyin 3.30.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.30.0).
