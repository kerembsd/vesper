"""Pure hook prompt parsing, opt-out detection, and Antigravity transcript helpers (Layer 2)."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

HARNESS_SYNTHETIC_PROMPT_PREFIXES = (
    "<task-notification>",
    # Claude Desktop linked-session completion/status notifications (#566).
    "<system-reminder>",
    "Another Claude session sent a message:",
    "<agent-message",
    "<local-command-caveat>",
    "<command-name>",
    "<local-command-stdout>",
    # Codex Desktop drafts the composer's suggestion in a thread/fork with this prompt (#373). Its
    # UserPromptSubmit payload carries no field that tells the fork apart, so the text decides.
    "This is an app-generated request for a suggested next user message.",
)


SYNTHETIC_ORIGIN_KINDS = frozenset({"task-notification", "peer", "coordinator"})


OPT_OUT_TAGS = ('[kaydetme]', '[nosave]')


def has_opt_out(text):
    folded = text.casefold() if isinstance(text, str) else ''
    return any(tag in folded for tag in OPT_OUT_TAGS)


_VOICE_NOTE = re.compile(
    r"\A\s*<system-reminder>\s*The first line of text after this note that is not a system reminder"
    r"\s+came from a voice call that the user started from this session\.[^<]*</system-reminder>\s*",
    re.I,
)


_LEADING_NOTE = re.compile(
    r"<system-reminder>[^<]*(?:<(?!/?(?i:system-reminder)[\s/>])[^<]*)*</system-reminder>\s*"
)


_REMINDER_CLOSE = re.compile(r"</system-reminder(?=[\s/>]|$)", re.I)


def _strip_voice_note(text):
    voice = _VOICE_NOTE.match(text)
    if not voice:
        return text
    start = voice.end()
    while note := _LEADING_NOTE.match(text, start):
        # A second closing tag may belong to the same reminder.
        if _REMINDER_CLOSE.match(text, note.end()):
            break
        start = note.end()
    rest = text[start:]
    return rest if rest.strip() else text


def prompt_text(payload):
    """The user's prompt as text; retrieval and the opt-out check need a string. Claude Code (checked on 2.1.285,
    where task notifications arrive as <task-notification> text), Codex and the bundled OpenCode, Hermes and OMP
    adapters send a string; null or a list of content blocks from any other caller must not crash the turn."""
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if isinstance(prompt, str):
        return _strip_voice_note(prompt)
    if isinstance(prompt, list):
        parts = [part if isinstance(part, str) else part.get("text") if isinstance(part, dict) else None for part in prompt]
        return _strip_voice_note("\n".join(part for part in parts if isinstance(part, str)))
    return ""


def _get_session_receipts(database, harness, session, since):
    """Every receipt of the edit window, oldest first.

    Same (harness, session, created_at) match as beyin_v3_projections.refresh_gaps. The
    learning check reads all of them: a later receipt can cite the note an earlier one
    lacked, or declare a learning after an earlier 'Öğrenilen: yok' (#1517).
    """
    from datetime import datetime
    import sqlite3
    if database.is_symlink():
        raise ValueError("database must not be a symlink")
    if not database.is_file():
        return []
    from beyin.fastpath import sqlite_file_uri
    db = sqlite3.connect(sqlite_file_uri(database, "mode=ro"), uri=True, timeout=1)
    try:
        rows = db.execute("SELECT payload FROM receipts WHERE instr(payload, ?) > 0", (session,)).fetchall()
    finally:
        db.close()
    found = []
    for (raw,) in rows:
        try:
            receipt = json.loads(raw)
            created = datetime.fromisoformat(receipt.get("created_at", "1970-01-01T00:00:00+00:00")).timestamp()
            if receipt.get("harness") == harness and receipt.get("session") == session and created >= since:
                found.append((created, receipt))
        except Exception:
            continue
    found.sort(key=lambda item: item[0])  # stable: equal times keep insertion order
    return [receipt for _, receipt in found]


def _get_session_receipt(database, harness, session, since):
    """The oldest receipt of the edit window, or None."""
    receipts = _get_session_receipts(database, harness, session, since)
    return receipts[0] if receipts else None


def reminder_opt_out(folder, digest, *, strict=False):
    """[kaydetme] for this session: .optout, or the empty .done/.kdone pair that hooks before #754 wrote.
    A pair the reminders wrote names its window, so it is not an opt-out.
    With strict=True, propagate I/O errors other than a missing marker."""
    folder = Path(folder)

    def marker_info(suffix):
        try:
            return os.lstat(folder / (digest + suffix))
        except FileNotFoundError:
            return None
        except OSError:
            if strict:
                raise
            return None

    if marker_info(".optout") is not None:
        return True
    legacy = (marker_info(suffix) for suffix in (".done", ".kdone"))
    if strict:
        legacy = tuple(legacy)  # Check both markers even if the first is absent.
    return all(info is not None and info.st_size == 0 for info in legacy)


ANTIGRAVITY_TRANSCRIPT_LIMIT = 2 * 1024 * 1024


ANTIGRAVITY_TRANSCRIPT_HEAD = 64 * 1024


def _parse_antigravity_steps(raw, *, start_at_zero=False):
    """Parse JSONL bytes into a contiguous {step_index: type} mapping, or None."""
    steps = {}
    expected = 0 if start_at_zero else None
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            return None
        index, kind = row.get('step_index'), row.get('type')
        if type(index) is not int or index < 0 or not isinstance(kind, str):
            return None
        if expected is not None and index != expected:
            return None
        steps[index] = kind
        expected = index + 1
    return steps


def _antigravity_transcript_steps(value):
    """Read only step metadata from a bounded Antigravity transcript.

    Files up to ANTIGRAVITY_TRANSCRIPT_LIMIT are parsed in full into one mapping
    (returned as (steps, steps)). Larger files read a bounded head and tail from
    the same already-opened descriptor so long sessions still filter subagent and
    wakeup turns without unbounded memory or I/O.
    """
    if not isinstance(value, str) or '\0' in value:
        return None
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != '.jsonl' or path.drive.startswith(('\\', '//')):
        return None
    try:
        info = path.lstat()
        reparse = stat.FILE_ATTRIBUTE_REPARSE_POINT
        if (not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & reparse
                or path.resolve(strict=True) != path):
            return None
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        flags |= getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return None
            if opened.st_size <= ANTIGRAVITY_TRANSCRIPT_LIMIT:
                raw = handle.read(ANTIGRAVITY_TRANSCRIPT_LIMIT + 1)
                if len(raw) > ANTIGRAVITY_TRANSCRIPT_LIMIT:
                    return None
                steps = _parse_antigravity_steps(raw, start_at_zero=True)
                return (steps, steps) if steps is not None else None
            head_raw = handle.read(ANTIGRAVITY_TRANSCRIPT_HEAD)
            tail_offset = opened.st_size - ANTIGRAVITY_TRANSCRIPT_LIMIT
            handle.seek(tail_offset - 1)
            prev = handle.read(1)
            tail_raw = handle.read(ANTIGRAVITY_TRANSCRIPT_LIMIT + 1)
        if len(tail_raw) > ANTIGRAVITY_TRANSCRIPT_LIMIT:
            return None
        nl = head_raw.rfind(b'\n')
        head_raw = head_raw[:nl + 1] if nl >= 0 else b''
        if prev != b'\n':
            nl = tail_raw.find(b'\n')
            tail_raw = tail_raw[nl + 1:] if nl >= 0 else b''
        head = _parse_antigravity_steps(head_raw, start_at_zero=True)
        tail = _parse_antigravity_steps(tail_raw, start_at_zero=False)
        if head is None or tail is None:
            return None
        if head and tail:
            if max(head) > max(tail):
                return None
            for index, kind in head.items():
                if index in tail and tail[index] != kind:
                    return None
        return head, tail
    except (OSError, RuntimeError, ValueError):
        return None


def _antigravity_tail(value):
    """Complete lines in the bounded tail of a regular, non-link Antigravity .jsonl transcript."""
    if not isinstance(value, str) or not value.strip() or '\0' in value or value.startswith(('\\', '//')):
        return None
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != '.jsonl' or path.drive.startswith(('\\', '//')):
        return None
    try:
        info = path.lstat()
        reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        if (not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & reparse
                or path.resolve(strict=True) != path):
            return None
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        flags |= getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return None
            start = max(0, opened.st_size - ANTIGRAVITY_TRANSCRIPT_LIMIT)
            if start:
                handle.seek(start)
            raw = handle.read(ANTIGRAVITY_TRANSCRIPT_LIMIT)
        lines = raw.split(b'\n')
        return lines[1:] if start else lines
    except (OSError, RuntimeError, ValueError):
        return None


def _antigravity_nonhuman_turn(payload, event):
    if os.environ.get('BEYIN_V3_FILTER_HARNESS_TURNS') == '0':
        return False
    initial = payload.get('initialNumSteps')
    last_input = payload.get('lastUserInput')
    if type(initial) is not int or initial < 0 or not isinstance(last_input, str):
        return False  # older clients do not supply these fields
    if event == 'PreInvocation' and initial == 0:
        return last_input == ''
    if event == 'Stop' and last_input != '':
        return False  # the parent can stop after planner steps
    parsed = _antigravity_transcript_steps(payload.get('transcriptPath'))
    if not parsed:
        return False
    head, tail = parsed
    if not tail or initial > max(tail) + 1:
        return False
    if event == 'PreInvocation':
        step_type = tail.get(initial - 1)
        if step_type is None:
            step_type = head.get(initial - 1)
        return step_type == 'PLANNER_RESPONSE'
    # Stop asks about the whole conversation: one USER_INPUT anywhere makes it human. A bounded
    # read of a long transcript decides only when its head and tail leave no unread step between
    # them (step 0 included); otherwise it fails open, as every read over the limit did before.
    if 0 not in head or (head is not tail and min(tail) > max(head) + 1):
        return False
    kinds = set(head.values()) | set(tail.values())
    return 'USER_INPUT' not in kinds and 'PLANNER_RESPONSE' in kinds


ANTIGRAVITY_WRITE_TOOLS = ('write_file', 'edit_file', 'code_action',
                           'write_to_file', 'replace_file_content', 'multi_replace_file_content')


ANTIGRAVITY_PATH_ARGS = ('Path', 'TargetFile', 'AbsolutePath')


def antigravity_tool_input(payload):
    """A Claude-shaped tool_input for one successful Antigravity file write, or None.

    Antigravity sends toolCall.name/args, not tool_input. A failed step (non-empty error) or
    any other tool changes no file, so it opens no edit window. A write without a known path
    argument keeps the pathless behaviour: it counts as an edit."""
    call = payload.get('toolCall')
    if not isinstance(call, dict) or call.get('name') not in ANTIGRAVITY_WRITE_TOOLS:
        return None
    if payload.get('error'):
        return None
    args = call.get('args')
    args = args if isinstance(args, dict) else {}
    for key in ANTIGRAVITY_PATH_ARGS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return {'file_path': value}
    return {}


def antigravity_session_marker(state, conversation):
    digest = hashlib.sha256(conversation.encode('utf-8', 'replace')).hexdigest()
    return Path(state) / 'antigravity-sessions' / (digest + '.json')


def _is_link_or_reparse(info):
    reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & reparse)


def antigravity_continued_stop(payload):
    """True for a Stop that ends work a Stop hook asked to continue (Claude's stop_hook_active).

    Antigravity documents continuationActive for this, but CLI 1.5.18 sent the Stop after a
    {"decision":"continue"} with continuationActive false and executionNum 1, while the first
    Stop of every user message had executionNum 0. Either signal counts; the one-shot reminder
    markers (.done, .kdone) stay the real loop guard."""
    count = payload.get('executionNum')
    return payload.get('continuationActive') is True or (type(count) is int and count > 0)


ANTIGRAVITY_NORMAL_TERMINATIONS = ('NO_TOOL_CALL', 'UNSPECIFIED')


def antigravity_abnormal_stop(payload):
    """True when an Antigravity Stop ended with an error or non-normal terminationReason.

    Antigravity sends terminationReason='NO_TOOL_CALL' with an empty error on a normal turn;
    USER_CANCELED, ERROR, MAX_INVOCATIONS, MAX_FORCED_INVOCATIONS, MAX_TOKEN_BUDGET_EXCEEDED,
    TERMINAL_STEP_TYPE, TERMINAL_CUSTOM_HOOK and INJECTED_RESPONSE must not be asked to
    continue. Absent or empty fields stay False so older clients keep normal Stop behaviour;
    UNSPECIFIED, the enum's zero value (no reason recorded), counts as absent. Other names the
    1.5.18 binary defines but its hook document does not list (CHAINED, EARLY_CONTINUE,
    HALTED_STEP) are not a normal end: the reminder waits for the next NO_TOOL_CALL Stop."""
    if not isinstance(payload, dict):
        return False
    err = payload.get('error')
    if isinstance(err, str) and err.strip():
        return True
    reason = payload.get('terminationReason')
    if isinstance(reason, str):
        reason = reason.strip()
        if reason and reason not in ANTIGRAVITY_NORMAL_TERMINATIONS:
            return True
    return False


def _antigravity_nonhuman_start(payload):
    """A native SessionStart without user input is a nested agent's conversation (#885)."""
    return (os.environ.get('BEYIN_V3_FILTER_HARNESS_TURNS') != '0'
            and payload.get('lastUserInput') == '')

