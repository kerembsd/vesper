# Vesper Advanced Reference

Read this file alongside `SKILL.md` only when a task uses one of the features below. All core rules from `SKILL.md` (language lock, external project target, `note-read`/`note-edit`, privacy scope) still apply.

## Workspace retrieval and cross-project access

For Workspace tasks in a new chat, map the user's display name to an area ID via `python3 vesper.py workspace list` / `workspace inspect` (do not ask the user for internal IDs), then run `python3 vesper.py context "<query>" --project AREA`. Plain `context` auto-selects when the query names a single active Workspace; pass `--project` if multiple are named. Do not strip the area name to fall back to global search.

Verify the canonical record's `id`, `source`, and current next step. If the area result only contains a homepage link, do not open the target via `note-read` or unscoped search; report the missing membership. A homepage link is neither a canonical record nor read/write permission.

To read a single record from another project when pre-selected or explicitly authorized by the user, add `workspace_readers: [area-id]` to the canonical note's frontmatter via `note-read`/`note-edit` and sync. A follow-up question or existing link is not authorization. Keep existing members; membership grants read-only access to that note. Remove only that member on revoke. Never expose `private`, untrusted, blocked, or excluded records this way, and never alter `remote_allowed: false`. Writing from a homepage still requires matching project and visibility.

Before opening a document linked from a canonical record, resolve the path relative to the **canonical note's** `source` folder, URL-decode (e.g., `%20`), and verify it exists. Do not guess moved paths without evidence. If a bare basename wikilink like `[[Form.txt]]` matches two files, report ambiguity and ask; do not assume `lint`'s first hit is right. Search only inside user-authorized areas and inventories—never scan the whole vault by filename. External file access is bounded by user scope.

## Rejected inferences and history

Never delete rejected `kind: inference` or `kind: preference` records: set `validity: rejected`, `rejected_reason`, and `rejected_at` (ISO date/timestamp) in frontmatter. Legacy `status: rejected` records are also excluded from current context. Inspect history intentionally with `python3 vesper.py history RECORD_ID`; do not apply past claims as current preferences. Update broader sources (like `Core.md`) if they repeat the claim. Before eliminating an option based on a valid inference, ask a neutral question clarifying current intent (unless asked not to).

## Purpose-built Workspace homepage

Design around the user's stated purpose and authorized file scope; do not force fixed templates. Never invent work, dates, or progress; a file's existence is not a task. If only filenames are permitted, do not open contents. Show a draft when scope suffices; ask only if ambiguity changes the draft. Do not re-ask already granted permissions.

Choose one path:
- For navigation, file inventory, or freeform text only: use normal `note-create`/`note-edit` with relative links. Do not fabricate `facts`, dates, progress, or tasks. Create real tasks via `task-create`.
- To sync selected single-line scalar `facts` from authorized canonical notes onto a homepage: use `homepage-create` directly (do not create an empty page first). Use `editable:false` for display-only, `editable:true` for two-way editing.

### Linking selected facts to a canonical record

Determine source notes and fields from the user's request; ask only if missing selection changes the outcome. Prepare the JSON without making the user fill it. Use `note-read`'s `sha256` for an existing page, or `null` for a new page. Source and page must be trusted, in the same active project scope, and matching visibility. Explicit `project` overrides folder mapping; blocked folders cannot be linked. Use `project:null` for unscoped pages; never change a source's project just to link it.

```json
{"source":"notes/Applications.md","expected_sha256":null,"title":"Applications","project":"applications","selections":[{"source":"notes/App-Evening.md","fields":[{"field":"facts.interview_date","label":"Interview date","editable":true}]}]}
```

Write to a temp UTF-8 JSON file and run `python3 vesper.py homepage-create --file REQUEST_JSON`. The command reads ID, value, and privacy markers from the live note. On SHA conflict, re-read and rebuild preserving intent. Recreating an already-linked page with different selections is rejected; do not retry or wipe old selections—offer a separate page.

Existing title, body, and personal notes are preserved; canonical records appear under linked subheadings with facts as separate items. Editable values belong to the canonical note; personal notes belong only to the page. Normal `note-edit`/`sync` reconciles both directions (opening a file does not). On `choose_value` conflict, present both values and apply the choice to that field only. On `read_only_field`, do not write to the source; revert the page cell to the live source value. Always check `workspace_homepages.conflicts` and `warnings` alongside `written`/`unchanged`; writing the canonical note does not prove the cell synced. Report only verified results.

### Example: updating a Workspace homepage

For plain Markdown status lines (without `homepage-create` linked facts): if linked, edit only the canonical note via `note-edit` and re-read the page checking `workspace_homepages.conflicts`/`warnings`.

When told "a reply arrived, I'll check again Friday", find matching records in the project and read them. If the incoming document says `B-17`, add the reply, Friday's step, and a link to the original document (leave external files in place and link via absolute `file:///` URL, e.g., `[Reply](file:///Docs/B-17%20reply.pdf)`). If evidence does not distinguish two records, ask one clarifying question. Re-read the canonical note, then use `note-edit` to update only the old status next to `[[B-17]]`, preserving surrounding text, and re-read to verify. If interrupted between writes, re-read both and finish only the missing edit.

## Strict completion contracts

For tasks whose completion must be pre-defined, add `"completion_contract":"strict"` and an observable `"completion_criterion":"..."`. Moving it to `done` requires `"evidence_refs":["notes/result.md"]` pointing to existing vault files that contain the task `id` as a standalone word (`T-10` or `T-1.2` does not match `T-1`). Put the ID only in the source actually recording the result; the task's own file cannot be its evidence. Do not alter the criterion inside the `done` update (change it separately first and tell the user). If evidence disappears when reopening from `done`, send `"evidence_refs":[]` in that update; do not re-close without new evidence. `cancelled` needs no evidence. Existing tasks work without opting in. `doctor` reports legacy completed tasks as info and broken strict contracts as needing attention. Evidence paths do not prove independent verification.

## Person notes

People in the user's life (colleagues, advisors, clients, family) live one note per person at `notes/people/<slug>.md` with `kind: person` (reuse any existing people folder). The optional template (`templates/person.md`) is off by default; enable via `python3 vesper.py preferences --person-template seed`. Before creating, search `python3 vesper.py context "Full Name"`; update if found, else `note-create`:

```json
{"source":"notes/people/ayse-yilmaz.md","text":"# Ayşe Yılmaz\n\n## Declared\n- 2026-10-12 (user): Department advisor.\n\n## Inference (pending approval)\n\n## Contacts\n\n## Sources\n","metadata":{"kind":"person","title":"Ayşe Yılmaz","aliases":["Ayşe hoca"],"facts":{"org":"Example University","role":"Associate Professor","relation":"advisor"},"visibility":"internal"}}
```

- `title` = full name; `aliases` = nicknames/usernames (both match search). Never open a second note for the same person; add an alias instead.
- User statements go dated into **Declared** promptly. Your guesses go into **Inference** and are not facts until confirmed. Do not re-ask answered details.
- Public-source info (org pages, publications) links into **Sources**; stay within public professional scope.
- Never write sensitive data (health, intimate life, political/religious views, finances); if explicitly requested, mark `visibility: private`. Delete a person note if the user asks.
- Person-related tasks are created with `task-create` and only linked from the person note.

## Implicit observations

Record explicit durable preferences/corrections via `Rules.md` in the right scope. Do not open an observation for things the user stated directly. Use observations only for implicit readings (tendency, reaction, underlying lesson): `python3 vesper.py observation add --session SESSION --type tendency|reaction|correction --text "<one-line reading>" --quote "<exact user quote>"` (never alter/fabricate the quote; secrets are rejected). Fetch pending items via `observation list` and present them once concisely (reading + quote side by side). On explicit "yes", run `observation approve <id> --confirm <confirm>` (use the exact code shown for that pair); on "no", run `observation reject <id> --reason "<reason>"`. Leave unclear/unanswered ones pending without follow-up questions, IDs, or command names. Never write approved observations to `Core.md`.

## Usage and automation preferences

Use the shared CLI when the user changes mode, interval, or context limits. Read `python3 vesper.py preferences` first, change only requested fields, and re-read (`py -3` on Windows). Settings persist across Claude, Codex, and Antigravity and survive updates:

- Economical: `python3 vesper.py preferences --profile economical`
- Normal: `python3 vesper.py preferences --profile normal`
- Manual / disable auto-checks: `python3 vesper.py preferences --profile manual`
- Interval 30 min: `python3 vesper.py preferences --interval-minutes 30`
- Disable auto-context, keep local checks: `python3 vesper.py preferences --context-mode off`
- Smaller context: `python3 vesper.py preferences --context-chars 2000`
- Opt-in secret filter on writes: `python3 vesper.py preferences --secret-filter on`
- Separate opening companion budget: `python3 vesper.py preferences --companion-context-chars 8000` (1000–24000; 0 uses `context-chars`; stored in local runtime folder). Claude Code moves hook context over 10,000 chars to a file and shows ~2,000 chars, so auto-context is capped at 9,500 chars there; Codex truncates the middle over 10,000 bytes, so auto-context stays under 10,000 bytes there.
- Memory file limits: `python3 vesper.py preferences --session-chars 3000 --threads-chars 8000` (0 disables; local runtime folder).
- Project-aware opening on global bridge (same project's last receipt + due tasks, counts only for other projects): `python3 vesper.py preferences --project-context on` (off by default; external repo bridge: `python3 vesper.py link / unlink / status`, TR aliases: `bagla / ayir / durum`).
- Parallel-session warning on first prompt (session ID + age only, no prompt text): `python3 vesper.py preferences --parallel-sessions on` (off by default; local runtime folder). Re-read files from disk before editing and check `git status` before committing.
- Mute component/skill: `python3 vesper.py preferences --exclude-component skills/vesper-doctor` (undo with `--include-component`; stored in `.vesper-exclusions.json`, applied on next install).

Profiles: **Normal** checks locally on every hook event with up to 5,000 chars context. **Economical** checks fresh on new session (up to 2,000 chars), then waits >=15 min between checks. **Manual** disables auto-checks and context; explicit CLI commands still work. Changing only interval does not leave manual mode; pass `--auto-sync on` to re-enable.

Intervals are not timers: checks run on the next client event after elapsed time (never while apps are closed). Refresh manually via `context` in economical/manual mode. The default engine makes no automatic calls to Luna, Sonnet, or other models (except opt-in `jev auto_context`). Local checks spend zero tokens; character limits are not token/cost guarantees. Any separate 15-min user automation is managed independently. Do not add paid timers, runners, or dependencies without request. This is a standalone local build; external updates are disabled.

## Optional Jev and sourced decision review

Jev is off by default. Never enable it, request API keys, or add per-turn consultations unasked. Check via `python3 vesper.py jev status`; disable via `python3 vesper.py jev off` and verify. On-demand project search: `python3 vesper.py context "<topic>" --project PROJECT --jev`. Automatic turn consultation also requires `jev on --enable auto_context`. For a keyless local model via separately installed `laya-serve` (`LAYA_HOST=127.0.0.1`, `LAYA_PORT=8765`), run `python3 vesper.py jev shadow --provider laya` then `jev status --check` (never install Laya/PyTorch in Vesper's env). Laya is shadow-only (records scores, alters nothing; `jev on --provider laya` returns `laya_shadow_only`). Return to Jev with `jev on --provider typesafe`.

Review original source, scope, date, and full quote before promoting knowledge. When Jev is enabled, `python3 vesper.py jev-memory --project PROJECT --file PROPOSAL_JSON` evaluates support, certainty, type, and relation to prior records under `review`. JSON: `status: proposed`, `project`, `claim`, `evidence` list (`record_id`, `source_sha256`, `quote`), and optional `prior_record_ids` (max 4 same-project records). Results never approve records or prove task completion. Do not promote transient ideas to preferences or treat cross-project differences as contradictions. `remote_allowed: false` keeps records local (never sent even by title); `visibility: private` stays out of auto-context.

## Session goals and undo

If session goals are enabled, update the short goal on direction shifts via `goal --session ID --harness claude|codex|antigravity --set "<new goal>"`. Review notes omitted from checkpoints with the user; add `"include_goal": true` to the card to reflect it in shared `Session.md`.

To undo a session's changes, run `session-undo --session-key KEY --plan` first (24-char `Receipt session` key from hook, or `--session ID` and `--client CLIENT`; narrow with `--note PATH`). Show files to revert, archive, and skip. After explicit user approval, run `--apply PLAN_ID` with the same filters (re-present if plan changed) and return the archive path.
