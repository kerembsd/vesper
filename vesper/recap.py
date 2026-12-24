"""Plain-language Turkish daily summary for `recap --human [--days N]`."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import unicodedata
from vesper.util import MAX_READ_BYTES, _is_link_or_reparse, _safe_regular_file
from vesper.source_filter import source_filter



MAX_THREADS_BYTES = 2 * 1024 * 1024
MAX_OPEN_TASKS_SHOWN = 15
MAX_OVERDUE_TASKS_SHOWN = 15
MAX_UNREADABLE_SHOWN = 15

# Bidirectional overrides can reorder terminal display; Cc covers ESC/BEL/etc.
_BIDI_CONTROLS = frozenset('\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')

_TR_ASCII = str.maketrans({
    'ğ': 'g', 'Ğ': 'G', 'ü': 'u', 'Ü': 'U', 'ş': 's', 'Ş': 'S',
    'ı': 'i', 'İ': 'I', 'ö': 'o', 'Ö': 'O', 'ç': 'c', 'Ç': 'C',
    '—': '-', '–': '-', '“': '"', '”': '"', '’': "'",
})

_NEXT_LINE = re.compile(
    r'(?i)^[ \t]*(?:[-*+][ \t]+)?(?:\*\*)?'
    r'(?:next(?:[ \t]+step)?|sonraki(?:[ \t]+ad[ıi]m)?|s[ıi]radaki(?:[ \t]+ad[ıi]m)?)'
    r'(?:[ \t]*\([^\n]*?\))?[ \t]*:(?:\*\*)?[ \t]*(.+?)[ \t]*$'
)

_PLACEHOLDER_NEXT = frozenset({'', '-', '—', 'none', '(none)', 'yok', '(yok)', 'n/a', 'tbd'})

_CLOSED_STATUSES = frozenset({
    'done', 'cancelled', 'canceled', 'kapandi', 'completed',
    'tamamlandi', 'iptal', 'closed', 'bitti', 'cozuldu', 'resolved',
    'archived', 'arsivlendi',
})

_STATUS_LABELS = {
    'waiting': 'waiting',
    'blocked': 'blocked',
    'inbox': 'unplanned',
}

_TR_CASE = str.maketrans({'I': 'ı', 'İ': 'i'})
_DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _turkish_key(text: str) -> str:
    return unicodedata.normalize('NFC', text).translate(_TR_CASE).casefold()


def plain_text(value) -> str:
    """One safe line from stored text: newlines fold, control and bidi characters become '?'."""
    text = str(value if value is not None else '').replace('\r\n', '\n').strip('\r\n')
    return ''.join(
        ' / ' if ch in '\n\r\u2028\u2029\x85' else
        ' ' if ch == '\t' else
        '?' if unicodedata.category(ch) == 'Cc' or ch in _BIDI_CONTROLS else ch
        for ch in text
    ).strip()


def write_human_output(text: str, stream=None) -> None:
    """Write human text safely even if stdout uses a legacy non-UTF-8 encoding."""
    target = sys.stdout if stream is None else stream
    try:
        print(text, file=target)
    except UnicodeEncodeError:
        encoding = getattr(target, 'encoding', None) or 'ascii'
        fallback = text.translate(_TR_ASCII)
        safe = fallback.encode(encoding, errors='replace').decode(encoding, errors='replace')
        print(safe, file=target)






def _ensure_period(sentence: str) -> str:
    text = sentence.rstrip()
    if not text:
        return ''
    if text[-1] in '.!?':
        return text
    return text + '.'




def evidence_counts(receipts):
    counts = {}
    for item in receipts.get('items', []):
        status = item.get('write_evidence')
        if status:
            counts[status] = counts.get(status, 0) + 1
    return counts


def evidence_sentence(counts):
    labels = [('verified', 'write observed'), ('partial', 'partially observed'),
              ('claim_only', 'claim only'), ('external', 'external work'), ('unknown', 'evidence unknown')]
    return 'Source changes in shown work records: ' + ', '.join(
        f'{counts[status]} {label}' for status, label in labels if counts.get(status)) + '.'


def _group_receipt_sessions(receipt_result: dict) -> list[dict]:
    """Group receipt items by session (one entry per session; sessionless receipts stay distinct)."""
    items = receipt_result.get('items') or []
    if not items:
        return []

    groups = []
    index_by_key = {}
    for item in items:
        source = item.get('source', '')
        session_id = item.get('session')
        key = (item.get('day'), item.get('client'), session_id) if session_id else (None, source)
        idx = index_by_key.get(key)
        if idx is None:
            index_by_key[key] = len(groups)
            groups.append({
                'day': item.get('day') or str(item.get('created_at', ''))[:10],
                'items': [item],
            })
        else:
            groups[idx]['items'].append(item)

    sessions = []
    for group in groups:
        # receipt_result['items'] is newest-first; reverse within a session so summaries read chronologically.
        ordered = list(reversed(group['items']))
        summaries = []
        seen_summaries = set()
        visible_refs = []
        seen_refs = set()
        links = []
        seen_links = set()
        private_refs = 0
        missing_refs = 0
        withheld_count = 0

        for item in ordered:
            if item.get('summary_withheld'):
                withheld_count += 1
            else:
                text = plain_text(item.get('summary', ''))
                if text and text not in seen_summaries:
                    seen_summaries.add(text)
                    summaries.append(text)
            for ref in item.get('refs') or []:
                cleaned = plain_text(ref)
                if cleaned and cleaned not in seen_refs:
                    seen_refs.add(cleaned)
                    visible_refs.append(cleaned)
            for link in item.get('links') or []:
                cleaned = plain_text(link)
                if cleaned and cleaned not in seen_links:
                    seen_links.add(cleaned)
                    links.append(cleaned)
            withheld = item.get('refs_withheld') or {}
            private_refs += int(withheld.get('private') or 0)
            missing_refs += int(withheld.get('missing') or 0)

        sessions.append({
            'day': plain_text(group['day']),
            'summaries': summaries,
            'all_withheld': bool(withheld_count and not summaries),
            'withheld_count': withheld_count,
            'refs': visible_refs,
            'links_count': len(links),
            'private_refs': private_refs,
            'missing_refs': missing_refs,
        })
    return sessions


def _collect_thread_nexts(vault: Path, state: Path | None) -> tuple[list[dict], bool]:
    """Read active Threads.md Next lines fail-open, obeying privacy, symlink, and fence guards."""
    try:
        from vesper.triage import _scan_allowed, _scan_exclusion_keys, _thread_topics, _threads_source
        from vesper.frontmatter import parse
    except Exception:
        return [], True

    try:
        source, reason = _threads_source(vault, state)
        if reason or source is None:
            return [], reason != 'off'
        try:
            source.stat()
        except FileNotFoundError:
            return [], False
        if not _safe_regular_file(source, vault, max_bytes=MAX_THREADS_BYTES):
            return [], True
        read_errors = []
        excluded, root_excluded = _scan_exclusion_keys(vault, state)
        if not _scan_allowed(source, vault, excluded, onerror=read_errors.append, root_excluded=root_excluded):
            return [], bool(read_errors)
        text = source.read_text(encoding='utf-8').lstrip('\ufeff')
        # Re-check full frontmatter so private/untrusted Threads.md never leaks.
        try:
            meta, _ = parse(text)
        except Exception:
            return [], True
        if isinstance(meta, dict):
            vis = str(meta.get('visibility') or '').strip().lower()
            if vis and vis not in ('public', 'internal'):
                return [], False
            from vesper.core_text import _untrusted
            if _untrusted(meta):
                return [], False
    except (OSError, ValueError, UnicodeError):
        return [], True

    found = []
    seen = set()
    try:
        for raw_title, body in _thread_topics(text):
            topic = re.sub(r'(?i)^(?:thread|konu):\s*', '', str(raw_title or '')).strip() or str(raw_title or '').strip()
            topic = plain_text(topic)
            for line in body.splitlines():
                match = _NEXT_LINE.match(line)
                if not match:
                    continue
                step = match.group(1).strip()
                if step.startswith('**') and step.endswith('**') and len(step) > 4:
                    step = step[2:-2].strip()
                step = plain_text(step)
                if step.casefold() in _PLACEHOLDER_NEXT:
                    continue
                key = (_turkish_key(topic), _turkish_key(step))
                if key not in seen:
                    seen.add(key)
                    found.append({'topic': topic, 'next': step})
                break
    except Exception:
        return found, True
    return found, False


def _parse_iso_day(raw) -> date | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if len(val) < 10 or not _DAY_RE.match(val[:10]):
        return None
    try:
        return date.fromisoformat(val[:10])
    except ValueError:
        return None


def _collect_tasks(store, db, local_today: date, allowed) -> tuple[list[dict], list[dict], bool]:
    """Collect visible, trusted, open tasks split into non-overdue and overdue lists."""
    try:
        from vesper.core_text import RETIRED_STATUSES, _status_word, _trusted_record, effective_visibility
        from vesper.hygiene import fold
        from vesper.triage import _heading_title, _unfenced_thread_lines
    except Exception:
        return [], [], True

    try:
        superseded = store._superseded_ids()
    except Exception:
        return [], [], True

    closed_statuses = _CLOSED_STATUSES | RETIRED_STATUSES
    open_tasks = []
    overdue_tasks = []
    seen_sources = set()

    try:
        rows = db.execute('SELECT payload FROM records ORDER BY id').fetchall()
    except Exception:
        return [], [], True

    incomplete = False
    for (payload,) in rows:
        try:
            record = json.loads(payload)
        except (TypeError, ValueError):
            incomplete = True
            continue
        if not isinstance(record, dict):
            incomplete = True
            continue
        if record.get('id') in superseded:
            continue
        if not _trusted_record(record):
            continue
        if effective_visibility(record) not in ('public', 'internal'):
            continue

        source = str(record.get('source') or '')
        if not source or source in seen_sources:
            continue
        parts = Path(source).parts[:-1]

        is_task = record.get('kind') == 'task'
        if not is_task and parts:
            top_folded = fold(parts[0])
            is_task = 'task' in top_folded or 'gorev' in top_folded
        if not is_task or not allowed(source):
            continue

        status = _status_word(record) or 'active'
        body_text = str(record.get('text') or '')
        if status not in closed_statuses and body_text:
            for line in _unfenced_thread_lines(body_text.splitlines()):
                match = re.match(r'(?i)^status:\s*(\S.*)', line.strip())
                if match:
                    body_status = _status_word({'status': match.group(1)})
                    if body_status in closed_statuses:
                        status = body_status
                        break
        if status in closed_statuses:
            continue

        seen_sources.add(source)
        title = str(record.get('title') or '').strip()
        if not title and body_text:
            title = _heading_title(body_text.splitlines())
        if not title:
            title = Path(source).stem
        title = plain_text(title)

        due_date = _parse_iso_day(record.get('due_at')) or _parse_iso_day(record.get('due'))
        if due_date is not None and due_date < local_today:
            overdue_tasks.append({
                'title': title,
                'source': plain_text(source),
                'due_date': due_date.isoformat(),
                'days_overdue': (local_today - due_date).days,
                'status': status,
            })
        else:
            open_tasks.append({
                'title': title,
                'source': plain_text(source),
                'due_date': due_date.isoformat() if due_date is not None else None,
                'due_today': due_date == local_today,
                'status': status,
            })

    overdue_tasks.sort(key=lambda item: (item['due_date'], _turkish_key(item['title'])))
    open_tasks.sort(key=lambda item: (item['due_date'] is None, item['due_date'] or '', _turkish_key(item['title'])))
    return open_tasks, overdue_tasks, incomplete


def _collect_inbox(vault: Path, state: Path | None, now_ts: float, allowed) -> dict:
    """Collect unprocessed inbox note counts fail-open."""
    try:
        from vesper.triage import scan_inbox
        report = scan_inbox(vault, now_ts, state=state, include_note=lambda path: allowed(path.relative_to(vault).as_posix()))
    except Exception:
        return {'count': 0, 'folders': [], 'scan_error': True}

    folders = []
    scan_error = report.get('status') in ('unavailable', 'partial')
    for row in report.get('folders') or []:
        if row.get('error'):
            scan_error = True
        notes = int(row.get('notes') or 0)
        if notes > 0:
            folders.append({
                'folder': plain_text(row.get('folder', '')),
                'notes': notes,
                'oldest_days': row.get('oldest_days'),
            })
    total = sum(f['notes'] for f in folders)
    return {'count': total, 'folders': folders, 'scan_error': scan_error}


def _classify_warning_kind(warning: dict) -> str | None:
    from vesper.projections import is_informational_sync_warning
    if is_informational_sync_warning(warning):
        return None
    kind = warning.get('kind')
    if kind == 'receipt_view':
        return 'receipt_view'
    reason = str(warning.get('reason') or '').lower()
    if 'conflict markers' in reason:
        return 'conflict_markers'
    if 'file sync' in reason:
        return 'sync_copy'
    if any(tok in reason for tok in ('utf-8', 'utf8', 'decode', 'surrogate', 'cesu-8')):
        return 'encoding'
    if any(tok in reason for tok in ('frontmatter', 'yaml', 'json', 'revision', 'metadata', 'mapping')):
        return 'frontmatter'
    return 'unreadable'


def _collect_unreadable_notes(sync_result: dict | None, allowed) -> list[dict]:
    """Turn sync warnings into deduplicated, privacy-safe unreadable note entries."""
    if not isinstance(sync_result, dict):
        return []
    from vesper.core_text import agent_sync_warnings
    visible, _held = agent_sync_warnings(sync_result.get('warnings'))
    items = []
    seen = set()
    for warning in visible:
        if not isinstance(warning, dict):
            continue
        source = warning.get('source')
        if not isinstance(source, str) or not source.strip():
            continue
        if not allowed(source):
            continue
        kind = _classify_warning_kind(warning)
        if kind is None:
            continue
        cleaned = plain_text(source)
        if cleaned in seen:
            continue
        seen.add(cleaned)
        items.append({'source': cleaned, 'kind': kind})
    return items


def _collect_over_limit_files(vault: Path, state: Path | None, store, allowed,
                             *, max_projects: int = 50) -> tuple[list[dict], bool]:
    """Collect over-limit companion files and clipped Rules.md files fail-open."""
    items = []
    seen = set()
    incomplete = False
    directory = None
    try:
        import vesper.companion as companion
        report = companion.hygiene(vault, state, include_projects=True)
        incomplete = report.get('status') == 'ambiguous_directory'
        directory = report.get('directory')
        for name, entry in (report.get('files') or {}).items():
            if (isinstance(entry, dict) and entry.get('over_limit')
                    and directory and allowed((Path(directory) / name).as_posix())):
                label = plain_text(name)
                if label not in seen:
                    seen.add(label)
                    items.append({
                        'path': label,
                        'chars': int(entry.get('chars') or 0),
                        'limit': int(entry.get('limit') or 0),
                        'kind': 'companion',
                    })
        for proj in report.get('projects') or []:
            proj_dir = proj.get('directory') or ''
            for name, entry in (proj.get('files') or {}).items():
                if (isinstance(entry, dict) and entry.get('over_limit')
                        and allowed((Path(proj_dir) / name).as_posix())):
                    label = plain_text((Path(proj_dir) / name).as_posix())
                    if label not in seen:
                        seen.add(label)
                        items.append({
                            'path': label,
                            'chars': int(entry.get('chars') or 0),
                            'limit': int(entry.get('limit') or 0),
                            'kind': 'companion',
                        })
    except Exception:
        incomplete = True

    # Check clipped Rules.md / project Rules.md (same measurement as doctor).
    try:
        if state is not None and store is not None:
            import vesper.companion as companion
            import vesper.preferences as preferences
            prefs = preferences.read(vault)
            if prefs.get('context_mode') != 'off':
                budget = companion.client_budget(
                    'claude', companion.opening_budget(state, prefs.get('context_chars', 8000))
                )
                rules = companion.rules_opening(store, budget)
                if rules and rules.get('clipped') and not rules.get('stale') and directory and allowed((Path(directory) / 'Rules.md').as_posix()):
                    label = plain_text(rules.get('source') or 'Rules.md')
                    if label not in seen:
                        seen.add(label)
                        items.append({
                            'path': label,
                            'chars': int(rules.get('chars') or 0),
                            'limit': int(rules.get('share') or budget),
                            'kind': 'rules',
                        })
                opening_report = {}
                for proj in companion.project_rules_opening(store, budget, max_projects=max_projects,
                                                            report=opening_report) or []:
                    if proj.get('clipped') and not proj.get('stale') and allowed(proj.get('source') or ''):
                        label = plain_text(proj.get('source') or proj.get('project') or 'Rules.md')
                        if label not in seen:
                            seen.add(label)
                            items.append({
                                'path': label,
                                'chars': int(proj.get('chars') or 0),
                                'limit': int(proj.get('share') or budget),
                                'kind': 'rules',
                            })
                if opening_report.get('checked', 0) < opening_report.get('total', 0):
                    # The scan cut project rule files (checked < total): keep the
                    # "lengths not fully checked" warning instead of a false clean result.
                    incomplete = True
    except Exception:
        incomplete = True

    return items, incomplete


def collect_daily_summary(
    vault: Path,
    state: Path | None,
    store,
    db,
    receipt_result: dict,
    sync_result: dict | None,
    allowed,
    *,
    days: int = 1,
    today: date | None = None,
    now: float | None = None,
) -> dict:
    """Gather all data for the plain-language daily summary without model calls."""
    vault = Path(vault).resolve()
    local_today = today or datetime.now(timezone.utc).astimezone().date()
    now_ts = time.time() if now is None else now

    sessions = _group_receipt_sessions(receipt_result)
    thread_nexts, threads_unavailable = _collect_thread_nexts(vault, state)
    open_tasks, overdue_tasks, tasks_unavailable = _collect_tasks(store, db, local_today, allowed)
    inbox = _collect_inbox(vault, state, now_ts, allowed)
    unreadable_notes = _collect_unreadable_notes(sync_result, allowed)
    over_limit_files, limits_unavailable = _collect_over_limit_files(vault, state, store, allowed)

    return {
        'days': int(days),
        'date': local_today.isoformat(),
        'sessions': sessions,
        'write_evidence': evidence_counts(receipt_result),
        'total_receipts': int(receipt_result.get('total', len(receipt_result.get('items') or []))),
        'shown_receipts': int(receipt_result.get('shown', len(receipt_result.get('items') or []))),
        'truncated_receipts': bool(receipt_result.get('truncated', False)),
        'undated_omitted': int(receipt_result.get('undated_omitted', 0)),
        'missing_source_omitted': int(receipt_result.get('missing_source_omitted', 0)),
        'threads_unavailable': threads_unavailable,
        'tasks_unavailable': tasks_unavailable,
        'limits_unavailable': limits_unavailable,
        'thread_nexts': thread_nexts,
        'open_tasks': open_tasks,
        'overdue_tasks': overdue_tasks,
        'inbox': inbox,
        'partial': (sync_result or {}).get('status') == 'degraded',
        'unreadable_notes': unreadable_notes,
        'over_limit_files': over_limit_files,
    }


def _format_session_line(session: dict, *, multi_day: bool) -> str:
    if session.get('all_withheld'):
        summary_text = 'Session summary withheld because sources could not be verified'
    else:
        summary_text = '; '.join(session.get('summaries') or [])
        if session.get('withheld_count'):
            summary_text = f'{summary_text}; 1 entry withheld' if summary_text else '1 entry withheld'

    evidence_parts = []
    refs = session.get('refs') or []
    if refs:
        shown = ', '.join(refs[:3])
        if len(refs) > 3:
            shown += f' and {len(refs) - 3} more'
        evidence_parts.append(f'refs: {shown}')
    missing = int(session.get('missing_refs') or 0)
    if missing > 0:
        evidence_parts.append(f'{missing} source file(s) missing')
    private = int(session.get('private_refs') or 0)
    if private > 0:
        evidence_parts.append(f'{private} private source(s) hidden')
    links_count = int(session.get('links_count') or 0)
    if links_count > 0:
        evidence_parts.append(f'{links_count} external link(s)')
    if not evidence_parts:
        evidence_parts.append('no additional source links specified')

    evidence_text = '; '.join(evidence_parts)
    prefix = f"On {session['day']}: " if multi_day and session.get('day') else ''
    body = f'{prefix}{summary_text}'
    if body and body[-1] in '.!?':
        return f'- {body} ({evidence_text[0].upper()}{evidence_text[1:]}.)'
    return f'- {body} ({evidence_text}).'


def _format_unreadable_line(item: dict) -> str:
    source = plain_text(item.get('source', ''))
    kind = item.get('kind', 'unreadable')
    if kind == 'conflict_markers':
        return f'- "{source}" has unresolved merge conflict markers; open the file and clear them.'
    if kind == 'encoding':
        return f'- "{source}" could not be read due to invalid text encoding; re-save it as UTF-8.'
    if kind == 'frontmatter':
        return f'- "{source}" has unreadable frontmatter; open it and fix the leading "---" block.'
    if kind == 'sync_copy':
        return f'- "{source}" looks like a sync conflict copy; compare with the original and delete the duplicate.'
    if kind == 'receipt_view':
        return f'- Manual edits in receipt view "{source}" were preserved; review and regenerate if needed.'
    return f'- "{source}" could not be read; open the file and check its format and contents.'


def _format_over_limit_line(item: dict) -> str:
    path = plain_text(item.get('path', ''))
    chars = int(item.get('chars') or 0)
    limit = int(item.get('limit') or 0)
    if item.get('kind') == 'rules':
        return (
            f'- Rules file "{path}" exceeds the opening limit ({chars} chars, limit {limit}); '
            'move long details into a separate note and shorten the rules.'
        )
    return (
        f'- "{path}" exceeds the recommended length ({chars} chars, limit {limit}); '
        'ask your agent to compact it so older entries move to the archive without deleting anything.'
    )


def format_human(result: dict) -> str:
    """Render the plain-language English daily summary with three clear headings."""
    summary = result.get('daily_summary') if isinstance(result.get('daily_summary'), dict) else result
    days = int(summary.get('days') or 1)

    # 1. Done today / Done in the last N days
    done_heading = '## Done today' if days == 1 else f'## Done in the last {days} days'
    done_lines = [done_heading]
    if summary.get('write_evidence'):
        done_lines.append(evidence_sentence(summary['write_evidence']))
    sessions = summary.get('sessions') or []
    if sessions:
        done_lines.append('Session summaries are based on agent records and are not independently verified.')
        for session in sessions:
            done_lines.append(_format_session_line(session, multi_day=days > 1))
    elif summary.get('partial'):
        done_lines.append('Some sources are missing, so not all session records could be checked.')
    else:
        if days == 1:
            done_lines.append('No session summary recorded today.')
        else:
            done_lines.append(f'No session summary recorded in the last {days} days.')

    if summary.get('truncated_receipts'):
        shown = int(summary.get('shown_receipts') or len(sessions))
        total = int(summary.get('total_receipts') or shown)
        remaining = max(0, total - shown)
        if remaining > 0:
            done_lines.append(f'Showing the {shown} most recent record(s); {remaining} more of {total} total.')
    undated = int(summary.get('undated_omitted') or 0)
    if undated > 0:
        done_lines.append(f'{undated} older record(s) with unreadable dates were omitted.')
    missing_sources = int(summary.get('missing_source_omitted') or 0)
    if missing_sources > 0:
        done_lines.append(f'{missing_sources} older record(s) whose files no longer exist were omitted.')

    # 2. Pending
    pending_lines = ['## Pending']

    for item in summary.get('thread_nexts') or []:
        topic = plain_text(item.get('topic', ''))
        step = plain_text(item.get('next', ''))
        if topic and step:
            pending_lines.append(_ensure_period(f'- Next step for open thread "{topic}": {step}'))

    open_tasks = summary.get('open_tasks') or []
    for task in open_tasks[:MAX_OPEN_TASKS_SHOWN]:
        title = plain_text(task.get('title', ''))
        st_label = _STATUS_LABELS.get(task.get('status', ''), '')
        st_part = f' ({st_label})' if st_label else ''
        if task.get('due_today'):
            due_part = ' (due: today)'
        elif task.get('due_date'):
            due_part = f" (due: {plain_text(task['due_date'])})"
        else:
            due_part = ''
        pending_lines.append(f'- Open task: "{title}"{st_part}{due_part}.')
    if len(open_tasks) > MAX_OPEN_TASKS_SHOWN:
        extra = len(open_tasks) - MAX_OPEN_TASKS_SHOWN
        pending_lines.append(f'- {extra} more open task(s).')

    inbox = summary.get('inbox') or {}
    inbox_count = int(inbox.get('count') or 0)
    inbox_folders = inbox.get('folders') or []
    if inbox_count > 0:
        if len(inbox_folders) == 1:
            row = inbox_folders[0]
            folder_name = plain_text(row.get('folder', 'inbox'))
            oldest = row.get('oldest_days')
            age_part = f' (oldest added {int(oldest)} day(s) ago)' if isinstance(oldest, int) and oldest > 0 else ''
            pending_lines.append(f'- {inbox_count} note(s) waiting in inbox ({folder_name}){age_part}.')
        elif len(inbox_folders) > 1:
            parts = ', '.join(f"{plain_text(r.get('folder', ''))}: {int(r.get('notes', 0))}" for r in inbox_folders[:5])
            pending_lines.append(f'- {inbox_count} unprocessed note(s) waiting in inbox ({parts}).')
        else:
            pending_lines.append(f'- {inbox_count} note(s) waiting in inbox.')

    overdue_tasks = summary.get('overdue_tasks') or []
    if summary.get('threads_unavailable'):
        pending_lines.append('Open threads could not be checked.')
    if summary.get('tasks_unavailable'):
        pending_lines.append('Not all tasks could be checked.')
    if inbox.get('scan_error'):
        pending_lines.append('Inbox could not be checked completely.')
    if summary.get('partial'):
        pending_lines.append('Some sources could not be read, so pending items may be incomplete.')
    if len(pending_lines) == 1:
        if overdue_tasks:
            pending_lines.append('No other pending threads, tasks, or inbox notes; overdue tasks are listed below.')
        else:
            pending_lines.append('No pending threads, tasks, or inbox notes.')

    # 3. Needs your attention
    attention_lines = ['## Needs your attention']
    attention_count = 0

    unreadable = summary.get('unreadable_notes') or []
    for item in unreadable[:MAX_UNREADABLE_SHOWN]:
        attention_lines.append(_format_unreadable_line(item))
        attention_count += 1
    if len(unreadable) > MAX_UNREADABLE_SHOWN:
        extra = len(unreadable) - MAX_UNREADABLE_SHOWN
        attention_lines.append(f'- {extra} more unreadable note(s); check their formatting.')

    for item in summary.get('over_limit_files') or []:
        attention_lines.append(_format_over_limit_line(item))
        attention_count += 1

    for task in overdue_tasks[:MAX_OVERDUE_TASKS_SHOWN]:
        title = plain_text(task.get('title', ''))
        due_date = plain_text(task.get('due_date', ''))
        days_overdue = int(task.get('days_overdue') or 0)
        attention_lines.append(
            f'- Task "{title}" was due on {due_date} ({days_overdue} day(s) overdue); '
            'complete it or set a new due date.'
        )
        attention_count += 1
    if len(overdue_tasks) > MAX_OVERDUE_TASKS_SHOWN:
        extra = len(overdue_tasks) - MAX_OVERDUE_TASKS_SHOWN
        attention_lines.append(f'- {extra} more overdue task(s); review their due dates.')

    if inbox.get('scan_error'):
        attention_lines.append('- One of the inbox folders could not be read; check permissions and rerun recap.')
        attention_count += 1

    if summary.get('partial') and not unreadable:
        attention_lines.append('Some sources could not be read. Summary may be incomplete.')
        attention_count += 1

    if summary.get('limits_unavailable'):
        attention_lines.append('Not all file length limits could be checked.')
        attention_count += 1
    if summary.get('tasks_unavailable'):
        attention_lines.append('Not all overdue tasks could be checked.')
        attention_count += 1

    if attention_count == 0:
        attention_lines.append('Nothing needs your attention right now.')

    sections = ['\n'.join(done_lines), '\n'.join(pending_lines), '\n'.join(attention_lines)]
    return '\n\n'.join(sections)
