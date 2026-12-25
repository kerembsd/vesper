# Mobile Inbox

Opt-in, offline-first note capture from iPhone into Vesper via iCloud Drive JSON files.

## Design

- **No server, no open ports, no extra dependencies, no LLM calls.**
- **Opt-in by default.** Disabled unless you run `python3 vesper.py mobile-inbox enable`. Existing Vesper vaults and hooks are unchanged.
- **Privacy boundary.** Only the `Mobile Inbox` folder lives in iCloud Drive. The Vesper vault, SQLite index, caches, keys, and local transfer ledger (`<state>/mobile_inbox/`) stay strictly on your Mac.
- **Local context only.** Imported notes live under `notes/personal/` with `visibility: "internal"` and `remote_allowed: false`. They are searchable locally (`search`, `context`) and excluded from remote advisors (Jev).
- **Non-destructive.** Original mobile `.json` files in iCloud Drive are never deleted or modified.
- **Zero rewriting.** Note text (English, Turkish, or any UTF-8 language) is preserved verbatim. `captured_at` stores the phone's UTC timestamp; `created_at` / `updated_at` are stamped deterministically by Vesper at import time.

## Capture JSON Schema

Each capture is a separate UTF-8 `.json` file (max 512 KiB):

```json
{
  "schema": 1,
  "uuid": "11111111-1111-4111-8111-111111111101",
  "captured_at": "2026-12-25T14:30:00Z",
  "title": "Optional title",
  "text": "Verbatim note or dictated text.",
  "input_mode": "dictation",
  "device": "iPhone",
  "tags": ["idea"]
}
```

Required fields: `uuid` (RFC 4122, alias `id`), `captured_at` (timezone-aware ISO-8601), `text` (non-empty UTF-8 string). Unknown keys (including attempts to inject `visibility`, `remote_allowed`, or `trust`) are rejected. Escaped lone surrogates in `text`, `title`, `tags`, or `device` are rejected per file without blocking valid captures in the same batch.

## iPhone Shortcuts Setup

### 1. Create the iCloud Drive folder
- On your iPhone, open **Files → iCloud Drive**, create a folder named `Vesper`, and inside it create `Mobile Inbox`.
- On macOS, this maps to:
  `~/Library/Mobile Documents/com~apple~CloudDocs/Vesper/Mobile Inbox`

### 2. Create the Shortcut (Text or Dictation)
1. Open the **Shortcuts** app and tap **+** to create a new shortcut (for example, `Vesper Note`).
2. **Action 1 — Capture input:**
   - **For typed notes:** *Ask for Input* → Input Type: `Text`, Prompt: `Note`.
   - **For voice dictation:** *Dictate Text* → choose your language.
3. **Action 2 — Unique ID:** *Create UUID* → keep the output as `UUID`.
4. **Action 3 — UTC timestamp:** *Date* → *Format Date*:
   - Date Format: `Custom`
   - Format String: `yyyy-MM-dd'T'HH:mm:ss'Z'`
   - Time Zone: `GMT` / `UTC`
5. **Action 4 — Dictionary:** Add these keys:
   - `schema` (Number): `1`
   - `uuid` (Text): `[UUID]`
   - `captured_at` (Text): `[Formatted Date]`
   - `text` (Text): `[Provided Input / Dictated Text]`
   - `input_mode` (Text): `text` (use `dictation` for the voice shortcut)
   - `device` (Text): `iPhone`
   *(Optional: add `title` or a `tags` list.)*
6. **Action 5 — Save as JSON file:**
   - *Save File* → File: `[Dictionary]` (iOS Shortcuts serializes a Dictionary as JSON)
   - Turn **off** *Ask Where to Save*
   - Destination: `iCloud Drive/Vesper/Mobile Inbox/`
   - Subpath / Filename: `[UUID].json`
   - Optionally turn **off** *Overwrite If File Exists*.
7. Tip: Pin the shortcut to your Home Screen, Lock Screen, or Action Button for one-tap capture.

## Quick Setup (Mac)

Simply tell your agent: **"Enable Mobile Inbox."** Your agent runs the opt-in setup below and walks you through the iPhone Shortcut steps.

## CLI Reference

Run from your vault root (for manual setup or troubleshooting):

```sh
# Opt in and install the macOS launchd job (runs at login and every 120s)
python3 vesper.py mobile-inbox enable

# Optional: custom inbox directory or interval
python3 vesper.py mobile-inbox enable --inbox-dir "/path/to/Mobile Inbox" --interval 120

# Inspect status and counts (submitted / imported / pending / duplicate / rejected)
python3 vesper.py mobile-inbox status

# Run one immediate ingestion pass
python3 vesper.py mobile-inbox run

# Retry pending items and secret-rejected items (e.g. after enabling secret_filter)
python3 vesper.py mobile-inbox retry

# Disable and unload/remove the launchd job (keeps all notes and history)
python3 vesper.py mobile-inbox disable
```

## Idempotency & Safety

- Local ledger: `<state>/mobile_inbox/ledger.sqlite3` tracks `inbox_files` and `imported_uuids`.
- Same UUID + identical payload → recorded as `duplicate`; no duplicate note created (including same-batch copies).
- Same UUID + different payload → recorded as `rejected` (`uuid_conflict`); existing note is never overwritten (including same-batch conflicts).
- Filenames use UTC timestamp + UUID only (`notes/personal/YYYYMMDD-HHMMSS-<uuid>.md`), so titles or body text never leak into filenames.
- Files still syncing (`*.icloud` placeholders) or newer than `--settle-seconds` (default `2.0`) remain `pending`.
- Truncated JSON files rejected as `invalid_json` are re-read automatically once their file size or modification time changes.
- Non-blocking lock (`<state>/mobile_inbox/run.lock`) prevents concurrent runs from racing (`status: "busy"`).
- Secret filtering respects `vesper.py preferences --secret-filter`: masks secrets when `on`, refuses secret-bearing captures (`secret_rejected`) when `off`.
- Every staged note is promoted to `imported` only after `verify_indexed_notes` confirms disk bytes and SQLite index readback for that specific row.
- Uninstalling Vesper safely disables Mobile Inbox and unloads its `launchd` job after uninstall succeeds while preserving all imported notes and ledger history.

## Attribution

Non-blocking file locking, atomic JSON persistence, line-break sanitization, and slugification patterns are adapted from [AvenoxBeyin v3.35.0](https://github.com/avenoxai/avenoxbeyin/tree/v3.35.0) (`beyin_v3_devices.py`, `beyin_v3_ingest_server.py`) under the MIT License.

## Verification Note

Automated tests (`tests/test_mobile_inbox.py`) and benchmarks (`benchmarks/mobile_inbox_bench.py`) verify all behaviors using offline temporary directories. Real iPhone Shortcuts + iCloud Drive sync timing has **not** yet been tested in CI and should be verified once on your own device after enabling.
