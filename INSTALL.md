# Installing Vesper

The simplest way to install Vesper is to open your target vault folder in Claude Code, Codex, or Antigravity and send:

> `https://github.com/kerembsd/vesper` — *Install Vesper into this folder.*

This guide is the official step-by-step protocol for AI agents and manual terminal users.

---

## Prerequisites

- **Python 3.11 or newer** (`python3 --version` on macOS/Linux, `py -3 --version` or `python --version` on Windows).
- Zero external packages required (Python standard library only).
- A target vault folder (for example, an existing or empty Obsidian vault) and a **separate state directory outside the vault**.

---

## Official Agent Installation Protocol

When the user asks you to install Vesper into a target folder, follow these steps in order:

### 1. Inspect the target vault and state path
- Confirm the exact target vault directory path.
- Check whether Vesper is already installed (`.vesper-version`, `.vesper-runtime.json`, `vesper.py`, `memory/Core.md`).
- **Never overwrite or delete** existing personal notes, `memory/Core.md` content, or user files.
- Choose a `--state` directory **outside** the vault (for example, `~/.local/state/vesper/<vault-name>` on macOS/Linux or `%LOCALAPPDATA%\Vesper\<vault-name>` on Windows). If `.vesper-runtime.json` already exists, reuse its recorded `state` path.

### 2. Download the official release package and verify SHA-256
Download both artifacts for the target version from [GitHub Releases](https://github.com/kerembsd/vesper/releases) into a temporary directory **outside** the vault:

- `vesper-<version>.zip`
- `SHA256SUMS.txt`

Verify the checksum before extracting:

```sh
# macOS
shasum -a 256 -c SHA256SUMS.txt

# Linux
sha256sum -c SHA256SUMS.txt
```

```powershell
# Windows (PowerShell)
Get-FileHash .\vesper-<version>.zip -Algorithm SHA256
# Confirm the hash matches the value in SHA256SUMS.txt
```

Extract the archive outside the vault (for example, `/tmp/vesper-<version>`).

### 3. Preview with `--plan`
Always preview what will be written before touching the vault:

```sh
python3 -B /path/to/vesper-<version>/install.py --vault /path/to/vault --state /path/to/state --plan
```

Check the output to confirm no personal files are replaced.

### 4. Install, index, and verify health
```sh
python3 -B /path/to/vesper-<version>/install.py --vault /path/to/vault --state /path/to/state
cd /path/to/vault && python3 vesper.py sync --passages
python3 vesper.py doctor --json
```

On Windows, replace `python3` with `py -3` if needed.

### 5. Client hook approvals
- **Claude Code:** Vesper installs project-level hooks in `.claude/settings.local.json`. Approve them if Claude Code prompts for hook execution or trust.
- **Codex:** Vesper installs hooks in `.codex/hooks.json`. Approve the workspace hook prompt if displayed.
- **Antigravity:** Vesper installs hooks in `.agents/hooks.json` and instructions in `AGENTS.md`. Restart or open a new session if hooks were just added.

### 6. Optional post-install personalization (3–5 questions)
Check `memory/Core.md` first:
- **If `memory/Core.md` already has personalized content:** leave it completely untouched.
- **If `memory/Core.md` is blank or newly created:** ask 3–5 short, optional questions in the user's language:
  1. Preferred name, language, and main focus (what you are working on).
  2. Working style and tone preferences (concise, direct, skeptical, etc.).
  3. Rejection criteria or hard boundaries (topics or suggestions to avoid).
  4. Expectations from a thinking partner.
  5. *(Optional)* Any concrete quality anchor or blind spot to watch for.

Save the answers safely to `memory/Core.md` (and any clearly durable project notes if shared), then run:

```sh
python3 vesper.py sync
```

Offer optional features briefly (all **off by default**):
- **iPhone Mobile Inbox** ([docs/MOBILE-INBOX.md](docs/MOBILE-INBOX.md))
- **Chat Memory Import** (`/vesper-import`)
- **Secret Filter** (`vesper.py preferences --secret-filter on`)
- **External Code Repo Linking** (`vesper.py link ...`)
- **Advanced:** Jev / Laya Advisor, Note Language, Person Template, Session / Context tuning.

### 7. Verify recall in a new chat
Ask the user to open a **new chat** in the exact same vault folder and ask:

- English: *"Who am I and what do you remember about me?"*
- Turkish: *"Ben kimim ve benim hakkımda neleri hatırlıyorsun?"*

The agent should answer using the **exact unique details** the user provided, citing the source note (`memory/Core.md`).

---

## Troubleshooting First-Run Issues

- **New chat does not recall your answers:** Confirm you ran `python3 vesper.py sync` after editing `memory/Core.md`, and that the new chat is opened in the same vault folder containing `vesper.py` and `.vesper-runtime.json`.
- **Hooks did not run or permission was denied:** Run `python3 vesper.py doctor --verbose` and approve the client's hook/trust prompt (or re-run `vesper.py` once manually to check the error).
- **Empty search results in another language:** Retry with translated subject words, or set `--note-language` via `vesper.py preferences`.
- **Multiple vaults or moved folder:** Pass `--rebind-state` only when intentionally moving an existing vault to a new path.

---

## Manual Terminal Installation

```sh
# 1. Verify and extract vesper-<version>.zip outside your vault
shasum -a 256 -c SHA256SUMS.txt
unzip vesper-<version>.zip -d /tmp/vesper

# 2. Preview, install, and build local indexes
python3 -B /tmp/vesper/install.py --vault /path/to/vault --state /path/to/state --plan
python3 -B /tmp/vesper/install.py --vault /path/to/vault --state /path/to/state
cd /path/to/vault && python3 vesper.py sync --passages
python3 vesper.py doctor
```

---

## Safe Manual Upgrade, Backup, Uninstall, and Rollback

Vesper has **no auto-updater**. All updates are explicit and reversible.

- **Backup first:** Copy your vault folder and `--state` directory to a separate backup location before upgrading.
- **Manual upgrade:** Download and verify the new `vesper-<new-version>.zip`, run `install.py --vault ... --state ... --plan` to inspect changes, then run `install.py --vault ... --state ...` followed by `python3 vesper.py sync --passages`.
- **Rollback:** Download and verify the previous release ZIP (`vesper-<old-version>.zip`), re-run `install.py --vault ... --state ...`, and run `python3 vesper.py sync --passages`.
- **Uninstall:** Run `python3 -B install.py --vault /path/to/vault --state /path/to/state --uninstall`. Vesper restores managed files, disables Mobile Inbox and unloads its `launchd` job (if enabled), and leaves all personal Markdown notes and ledger history untouched.

## Timestamp ownership

Vesper's managed writers use the machine clock, not model guesses. New human notes and companion starters receive UTC `created_at` and `updated_at`; edits and compaction update the latter without inventing older creation times. Use `checkpoint` for session/decision cards and the explicit `stamp_entries` option for new dated entries in `note-edit` (see the Vesper skill). Receipts retain their explicit local timezone offset. Generated views derive their dates from receipts. No-op writes and undo preserve previous dates. Direct Obsidian/user edits and imported old Markdown are never silently rewritten by sync; observed raw agent editor writes receive a reminder to use managed writers.
