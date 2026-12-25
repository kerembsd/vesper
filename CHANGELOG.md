# Changelog

All notable changes to Vesper are documented in this file.

## Versioning Policy

Vesper follows [Semantic Versioning](https://semver.org/):
- **MAJOR** (`vX.0.0`): incompatible vault format or CLI contract changes.
- **MINOR** (`v1.X.0`): backward-compatible features and optional integrations.
- **PATCH** (`v1.0.X`): bug fixes, security hardening, and documentation updates.
- **Prereleases** (`-beta.N`, `-rc.N`): tagged for testing before a stable release and marked as prerelease on GitHub Releases.

No auto-updater is included. Upgrades and rollbacks are explicit manual steps documented in [INSTALL.md](INSTALL.md).

## [1.0.1] — 2026-12-26

### Fixed
- Runtime-owned UTC creation and modification timestamps now cover new companion files, managed note edits, and companion compaction (including decision ledgers and archives).
- Session cards use the existing checkpoint writer; reject caller-supplied clock overrides and manually dated session-card headings. Opt-in recording-time markers support new journal entries and rules without asking the model to guess the date.
- Project templates receive runtime timestamps. Direct agent editor writes trigger a warning; external user edits and historical unknown dates remain untouched by sync.
- Preserve original creation times, actual event dates, no-op/idempotent behavior and exact undo history. No new runtime dependencies.
- Seven regression tests cover these paths; canonical temporary paths keep macOS CI portable.
- Doctor now explains that pending session events are normally processed by the Stop hook, instead of incorrectly recommending source sync. A real-queue regression test checks both output modes without adding work to sync.

Upgrade from the verified release ZIP using the manual upgrade procedure in [INSTALL.md](INSTALL.md). Back up the vault and outside-vault state first.

## [1.0.0] — 2026-12-25

First public release of Vesper.

### Core
- Local-first Markdown memory vault with strict outside-vault `--state` separation (Python 3.11+ stdlib only, zero external dependencies).
- SQLite FTS5 indexing with English and Turkish stemming, passage cache, and deterministic abstention for out-of-vault queries.
- Integration for Claude Code, Codex, and Antigravity via hooks, `AGENTS.md`, `CLAUDE.md`, and slash skills (`/vesper`, `/vesper-doctor`, `/vesper-audit`, `/vesper-import`).
- SHA-256 conflict-protected `note-read` / `note-edit` / `note-create`, tasks, idempotent receipts, and deterministic UTC `YYYY-MM-DDTHH:MM:SSZ` timestamps.
- Visibility boundaries (`public`, `internal`, `private`), optional Secret Filter, and external code repository linking.
- Opt-in offline-first **iPhone Mobile Inbox** via iCloud Drive JSON captures, macOS `launchd` scheduler, UUID ledger, UTC+UUID-only filenames, per-file surrogate rejection, and safe disable on uninstall.
- Optional **Jev / Laya** advisor (off by default).

### Verification & Distribution
- Cross-platform CI matrix: macOS, Linux, and Windows (Python 3.11 and 3.14).
- Clean allowlisted release ZIP (`vesper-1.0.0.zip`), `SHA256SUMS.txt`, and zero-install smoke test on all three operating systems.
- Reproducible offline benchmarks documented in [BENCHMARKS.md](BENCHMARKS.md).
- Known unverified real-device flows: real iPhone Shortcuts + iCloud Drive sync timing and interactive first-run hook approval prompts across all three desktop clients.
