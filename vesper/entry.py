#!/usr/bin/env python3
"""Vault-local entry point; configuration contains no credentials."""
import sys

if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    # Python put this script's folder, the vault root, first on sys.path. Nothing is imported from
    # the notes folder, and a stray json.py there must not replace the standard library.
    del sys.path[0]

if __name__ == "__main__" and sys.version_info < (3, 11):
    import os
    import shlex
    import shutil
    import subprocess

    # Match a versioned interpreter even when an older python3 occurs first on PATH.
    executable = next(filter(None, (shutil.which("python3.%d" % minor) for minor in range(11, 21))), None)
    command = ([executable] if executable else
               (["py", "-3.11"] if os.name == "nt" else ["python3.11"]))
    command.extend(sys.argv)
    example = subprocess.list2cmdline(command) if os.name == "nt" else " ".join(map(shlex.quote, command))
    sys.exit("Vesper requires Python 3.11+. Retry with a supported Python:\n" + example)

import importlib.util
import json
from pathlib import Path
import unicodedata
sys.dont_write_bytecode = True



JEV_MODES = {'off': 'off', 'shadow': 'shadow', 'on': 'on'}
_TURKISH_SAMPLE = 'çÇğĞıİöÖşŞüÜ'
_TURKISH_ASCII = str.maketrans({
    'ç': 'c', 'Ç': 'C',
    'ğ': 'g', 'Ğ': 'G',
    'ı': 'i', 'İ': 'I',
    'ö': 'o', 'Ö': 'O',
    'ş': 's', 'Ş': 'S',
    'ü': 'u', 'Ü': 'U',
    # Circumflex vowels of older spelling (Kâğıt, hâlâ) show up in note names and text.
    'â': 'a', 'Â': 'A', 'î': 'i', 'Î': 'I', 'û': 'u', 'Û': 'U',
})


def jev_mode(mode, provider):
    """Laya is shadow-only: a saved or hand-edited `on` still runs as shadow."""
    if provider == 'laya' and mode in ('shadow', 'on'):
        return 'shadow (only)'
    return JEV_MODES.get(mode, 'unknown')


def _doctor_jev_mode(mode, provider):
    """Plain Jev mode label for doctor --human."""
    if provider == 'laya' and mode in ('shadow', 'on'):
        return 'shadow (only)'
    return JEV_MODES.get(mode, 'unknown')


def update_lines(result):
    status = result.get('status', 'unknown')
    command = 'py -3' if sys.platform == 'win32' else 'python3'
    if status == 'available':
        lines = ['New release available: ' + str(result['version']),
                 'Release notes: ' + str(result['release_url']),
                 'To update: ' + command + ' vesper.py update']
    else:
        messages = {'disabled': 'Update notifications disabled (no action needed).',
                    'unknown': 'Update check has not run yet (no action needed).',
                    'recovery_required': 'Incomplete update or rollback found. To recover: ' + command + ' vesper.py recover',
                    'unavailable': 'Update check unavailable; current version could not be verified.',
                    'up_to_date': 'Vesper is up to date: ' + str(result.get('current_version', '?')),
                    'ahead': 'Installed version is ahead of the official stable release.'}
        lines = [messages.get(status, 'Release information unavailable.')]
    if result.get('checked_at'):
        from datetime import datetime, timezone
        lines.append('Last check: ' + datetime.fromtimestamp(result['checked_at'], timezone.utc).isoformat())
    return lines


def openrouter_calibration_lines(result):
    """Which OpenRouter answers may change results: only the measured model's (jev status)."""
    block = result.get('openrouter') or {}
    model, measured = ascii_text(block.get('model')), ascii_text(block.get('measured_model'))
    calibration = result.get('calibration')
    if calibration == 'measured':
        return ['OpenRouter: scores affect results only when the measured model (' + measured + ') answers.']
    if calibration == 'checked_per_answer':
        return ['OpenRouter model ' + model + ' may route to another version: scores apply only when ' + measured +
                ' answers; answers from other models are logged in shadow mode only.']
    return ['OpenRouter model ' + model + ' is not measured: its scores are logged in shadow mode only and do not '
            'change results. Measured model: ' + measured + '.']


def google_calibration_lines(result):
    """Which Gemini Decisions models may change results: the configured one, if measured (jev status)."""
    block = result.get('google') or {}
    model = ascii_text(block.get('model'))
    if result.get('calibration') == 'measured':
        return ['Google (Gemini Decisions): thresholds measured on ' + model + '. Responses do not report the model; '
                'try shadow mode on your own notes first.']
    measured = ', '.join(ascii_text(m) for m in block.get('measured_models') or []) or '?'
    return ['Google model ' + model + ' is not measured: its scores are logged in shadow mode only and do not '
            'change results. Measured models: ' + measured + '.']


def openai_calibration_lines(result):
    """OpenAI Decisions: no model is measured yet, so its scores never change results (jev status)."""
    block = result.get('openai') or {}
    model = ascii_text(block.get('model'))
    measured = ', '.join(ascii_text(m) for m in block.get('measured_models') or []) or 'none'
    if result.get('calibration') == 'checked_per_answer':
        return ['OpenAI (Decisions): scores change results only for answers from measured models (' + measured + ').']
    return ['OpenAI model ' + model + ' is not measured: its scores are logged in shadow mode only even when jev is on '
            'and do not change results. Measured models: ' + measured + '.']


def missing_policy_paths(policy):
    """A mistyped .vesper-remote.json entry matches nothing; say so in the human line too."""
    missing = len(policy.get('missing_folders') or []) + len(policy.get('missing_files') or [])
    return '; missing: ' + str(missing) if missing else ''


def jev_lines(result):
    """Shared by the jev command and the doctor summary; reads only reported fields."""
    lines = []
    laya = result.get('provider') == 'laya'
    if result.get('automatic_model_calls'):
        lines.append('Auto context is on: each turn sends your prompt and up to 8 candidate internal/public note titles'
                     ' plus a query-selected passage of up to 600 chars to '
                     + ('the local Laya server' if laya else 'the provider') +
                     '. Private notes are never sent.')
        if result.get('context_mode_notice'):
            lines.append("Warning: auto context only works with 'context_mode: turn'; current setting is '" +
                         ascii_text(result.get('context_mode', '?')) + "' (enable via: vesper.py preferences --context-mode turn).")
        if laya and not result.get('auto_context_applied'):
            lines.append('Laya runs in shadow mode only: auto-context scores are logged and do not alter context.')
    if laya:
        if result.get('mode_refused') == 'laya_shadow_only':
            lines.append('jev.json requests on mode, but Laya is shadow-only; results are unchanged.'
                         ' For on mode: jev on --provider typesafe.')
        if result.get('mode', 'off') != 'off':
            lines.append('Laya local server: ' + ascii_text(result.get('laya', {}).get('base_url')) +
                         '; start with LAYA_HOST=127.0.0.1. Scores are logged for evaluation and do not change results.')
    elif result.get('mode', 'off') != 'off' and not result.get('key_present'):
        lines.append(ascii_text(result.get('key_variable') or 'TYPESAFE_API_KEY') + ' missing: calls fall back to local results.')
    if (result.get('vercel') or {}).get('missing'):
        lines.append('Missing or unusable for Vercel: ' + ascii_text(', '.join(result['vercel']['missing'])) +
                     '. Both VERCEL_API_KEY and VERCEL_BASE_URL are required before requests are sent.')
    if result.get('provider') == 'openrouter' and result.get('mode', 'off') != 'off':
        lines += openrouter_calibration_lines(result)
    if result.get('provider') == 'google' and result.get('mode', 'off') != 'off':
        lines += google_calibration_lines(result)
    if result.get('provider') == 'openai' and result.get('mode', 'off') != 'off':
        lines += openai_calibration_lines(result)
    elif (result.get('mode', 'off') != 'off' and result.get('calibration_notice')
          and result.get('provider') not in ('google', 'openrouter', 'laya')):
        lines.append('Model is not measured: scores are logged only even when jev is on and do not change results.')
    policy = result.get('remote_policy') or {}
    if policy.get('status') == 'error':
        lines.append('Remote sharing policy (.vesper-remote.json) is invalid: ' + ascii_text(policy.get('error')) +
                     '. No Jev requests are sent until it is fixed.')
    elif policy.get('status') == 'ok':
        lines.append('Local-only policy (.vesper-remote.json): ' + str(len(policy.get('local_only_folders', []))) +
                     ' folder(s), ' + str(len(policy.get('local_only_files', []))) + ' file(s)' +
                     missing_policy_paths(policy) + '.')
    server = result.get('server')
    if isinstance(server, dict) and server.get('checked'):
        if server.get('reachable') and server.get('pinned_model_loaded'):
            lines.append('Laya server ready (' + ascii_text(server.get('device')) + ').')
        elif server.get('reachable'):
            lines.append('Laya server is reachable, but the pinned model is not loaded.')
        else:
            lines.append('Laya server unreachable: calls fall back to local results.')
    elif isinstance(server, dict) and server.get('reason') == 'not_applicable':
        lines.append('--check only probes the server when provider is laya.')
    return lines


def ascii_text(value):
    """Human lines stay ASCII even if a field ever carries something else; ESC/BEL become '?'."""
    text = str(value if value is not None else '?').encode('ascii', 'replace').decode('ascii')
    return ''.join('?' if unicodedata.category(ch) == 'Cc' else ch for ch in text)


def turkish_to_ascii(value):
    """Transliterate Turkish diacritics to ASCII equivalents without introducing '?'.

    NFC first: a decomposed name (s + U+0327, as macOS file names often arrive) would keep
    its combining mark and print as 's?'. A mark NFC cannot compose stays after an ASCII
    letter ('İ'.lower() is i + U+0307) and is dropped, so it does not print as 'i?'.
    """
    text = unicodedata.normalize('NFC', str(value if value is not None else '?')).translate(_TURKISH_ASCII)
    if not any(unicodedata.combining(ch) for ch in text):
        return text
    kept = []
    for ch in text:
        if unicodedata.combining(ch) and kept and kept[-1].isascii() and kept[-1].isalpha():
            continue
        kept.append(ch)
    return ''.join(kept)


def stream_supports_turkish(stream=None):
    """Return True when stream can encode Turkish diacritics without replacement."""
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, 'encoding', None)
    if not encoding:
        return True
    try:
        _TURKISH_SAMPLE.encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def safe_stream_text(text, stream=None):
    """Adapt text for stream encoding: keep UTF-8 Turkish when supported, else transliterate safely."""
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, 'encoding', None)
    if not encoding:
        return text
    adapted = text if stream_supports_turkish(target) else turkish_to_ascii(text)
    try:
        adapted.encode(encoding)
        return adapted
    except LookupError:
        return adapted.encode('ascii', 'replace').decode('ascii')
    except UnicodeEncodeError:  # composing first keeps decomposed Turkish letters on cp1254/cp857
        return unicodedata.normalize('NFC', adapted).encode(encoding, 'replace').decode(encoding)


def print_human(text, stream=None, *, styled=False):
    """Write human output safely for stream encoding without raising UnicodeEncodeError.

    When styled=True, text was rendered by beyin.formatters after sanitizing every untrusted field,
    so trusted ANSI SGR codes are preserved while stream encoding compatibility is still enforced.
    """
    target = sys.stdout if stream is None else stream
    payload = str(text if text is not None else '?') if styled else terminal_text(text)
    print(safe_stream_text(payload, target), file=target)


# Bidirectional overrides can reorder what a terminal shows (Trojan Source); category Cc covers ESC/BEL.
_BIDI_CONTROLS = frozenset('\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')


def plain_text(value):
    """One terminal line from stored text: newlines fold, control and bidi characters become '?'."""
    text = str(value if value is not None else '?').replace('\r\n', '\n')
    return ''.join(' / ' if ch in '\n\r\u2028\u2029\x85' else ' ' if ch == '\t' else
                   '?' if unicodedata.category(ch) == 'Cc' or ch in _BIDI_CONTROLS else ch for ch in text)


# Category Cc is exactly U+0000-U+001F and U+007F-U+009F; newline and tab keep the layout.
_TERMINAL_CONTROLS = {code: '?' for code in [*range(0x20), *range(0x7f, 0xa0), *map(ord, _BIDI_CONTROLS)]
                      if code not in (0x09, 0x0a)}


def terminal_text(value):
    """Multi-line terminal text: lines and tabs stay, every other control and bidi character becomes '?'."""
    return str(value if value is not None else '?').replace('\r\n', '\n').translate(_TERMINAL_CONTROLS)


def state_location_lines(location):
    """Doctor lines for the state_location warnings (#113); information only, never a status."""
    if not isinstance(location, dict):
        return []
    codes = {str(warning).split(':', 1)[0] for warning in location.get('warnings') or []}
    prefix = 'State location (info): '
    lines = []
    if 'note_folder_refused' in codes:
        lines.append(prefix + 'this client cannot open .vesper-note-write in the vault; note write commands will not'
                     ' work here. The folder is created accessible only to your account; sandboxed clients may lack access.'
                     ' Do not widen permissions; run the command outside the sandbox or in a regular terminal.')
    if 'state_split' in codes:
        lines.append(prefix + 'this vault has installed state folders on both sides of package redirection (' +
                     ', '.join(plain_text(root) for root in location.get('sibling_state_roots') or []) +
                     '). Sessions read different halves depending on packaging; pick the current one and consolidate.')
    if 'pinned_in_package_container' in codes:
        lines.append(prefix + 'the pinned state folder is inside an MSIX package container (Packages\\...\\LocalCache);'
                     ' resetting or reinstalling the package with another identity will lose this path.')
    if 'pin_resolves_elsewhere' in codes:
        lines.append(prefix + 'the pinned path resolves to a different directory in this process (' +
                     plain_text(location.get('pinned_resolves_here_to')) +
                     '). Run doctor from inside and outside the package to compare.')
    if 'pinned_state_not_absolute' in codes:
        lines.append(prefix + 'the state path in .vesper-runtime.json is not absolute on this machine; it may have'
                     ' been synced from another OS. vesper.py is using this machine\'s default state directory.'
                     ' Install files are machine-local.')
    if 'pinned_state_empty' in codes:
        lines.append(prefix + 'no installation found in the pinned state folder. If the folder moved, rerun the'
                     ' installer with the new --state path.')
    if 'effective_state_differs' in codes:
        lines.append(prefix + 'this run is reading a different state folder than the pinned location.')
    return lines


def receipt_line_endings_lines(report):
    """Doctor line for the receipt line-ending warning (#205); information only, never a status."""
    if isinstance(report, dict) and report.get('status') == 'warning':
        return ['Receipt line endings (info): core.autocrlf=true and receipts/ is not pinned; receipts from another'
                ' machine may check out with CRLF and trigger conflict errors.'
                ' Add "receipts/** -text" to .gitattributes.']
    return []


def privacy_spelling_count(result):
    """How many notes the last stored sync kept private or read through a non-standard spelling (#963).

    doctor carries only this count, never the paths; `sync` names the notes.
    """
    health = result.get('hook-health.json') if isinstance(result.get('hook-health.json'), dict) else {}
    sync_info = health.get('sync') if isinstance(health.get('sync'), dict) else {}
    count = sync_info.get('privacy_frontmatter_count')
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def sync_copy_lines(result):
    """Sync lines for file-sync copies (#205): a stamped copy is out of the index, a numbered one is only listed."""
    lines = []
    stamped = [w for w in result.get('warnings') or [] if isinstance(w, dict) and str(w.get('reason', '')).startswith('file sync')]
    for warning in stamped:
        lines.append('Sync conflict copy excluded from index: ' + plain_text(warning.get('source')) +
                     '. Compare with the original note, keep the right side, and delete the other.')
    for candidate in result.get('sync_copy_candidates') or []:
        same = candidate.get('same_content')
        lines.append('Possible sync copy: ' + plain_text(candidate.get('source')) + ' / ' + plain_text(candidate.get('original')) +
                     {True: ' (same content)', False: ' (different content)'}.get(same, '') +
                     '. Both are indexed; rename if distinct, or delete the duplicate.')
    extra = (result.get('sync_copy_candidate_count') or 0) - len(result.get('sync_copy_candidates') or [])
    if extra > 0:
        lines.append('+' + str(extra) + ' more possible copy/copies; use --json for details.')
    return lines


def passage_cache_lines(passages):
    """The sync --passages line: whether prompt-context jobs now find a complete cache."""
    status = passages.get('status')
    if status == 'complete':
        return ['Passage cache ready: ' + str(passages.get('records', 0)) + ' record(s), ' +
                str(passages.get('seconds', 0)) + ' s.']
    if status == 'pending':
        return ['Passage cache incomplete: state directory is not writable or cache limit was exceeded.']
    return ['Passage cache failed: ' + plain_text(str(passages.get('error', status))) + '.']


def privacy_frontmatter_lines(result):
    """Sync lines for non-standard privacy frontmatter warnings (#963)."""
    items = [w for w in result.get('warnings') or []
             if isinstance(w, dict) and w.get('kind') == 'privacy_frontmatter']
    if not items:
        return []
    lines = []
    for warning in items[:5]:
        lines.append('Privacy frontmatter warning (' + plain_text(warning.get('source')) + '): ' +
                     plain_text(warning.get('reason')))
    if len(items) > 5:
        lines.append('+' + str(len(items) - 5) + ' more privacy frontmatter warning(s); use --json for details.')
    return lines


def supersedes_lines(issues, count):
    """Present existing sync/doctor findings only; do not guess or remember a target."""
    issues = issues or []
    count = max(count or 0, len(issues))
    if not count:
        return []

    def field(value):
        text = plain_text(value)
        return text[:157] + '...' if len(text) > 160 else text

    reasons = {'ambiguous supersedes reference': 'matches multiple notes',
               'unresolved supersedes reference': 'target not found',
               'supersedes reference points to the note itself': 'points to the note itself',
               'supersedes reference is part of a cycle': 'part of a cycle'}
    lines = ['Supersedes warning: ' + str(count) + ' reference(s) currently retire no note; '
             'previously retired notes may re-enter context.']
    for issue in issues[:3]:
        reason = issue.get('reason')
        lines.append('  - ' + field(issue.get('source')) + ' -> ' + field(issue.get('value')) +
                     ' (' + field(reasons.get(reason, reason)) + ')')
    if count > min(3, len(issues)):
        lines.append('+' + str(count - min(3, len(issues))) + ' more reference(s).')
    lines.append('Check the target and direction; specify the note by explicit id or full vault path. Details: --json.')
    return lines


def index_exclusion_lines(report, pruned=False):
    """Lines for the user's index exclusions (state/index.json, index-root.json); shared by doctor, sync and preferences."""
    if not isinstance(report, dict):
        return []
    if report.get('status') == 'unavailable':
        return ['Index scope could not be checked (' + plain_text(report.get('error', 'unknown')) +
                '); index exclusion settings and folder hints could not be verified.']
    lines = []
    if report.get('excluded_dirs'):
        lines.append('Excluded directory names (your list, any depth): ' +
                     ', '.join(plain_text(name) for name in report['excluded_dirs']) +
                     (' (' + str(report.get('pruned', 0)) + ' dir(s) skipped in this scan)' if pruned else '') + '.')
    if report.get('root_excluded_dirs'):
        show_pruned = pruned and not report.get('excluded_dirs')
        lines.append('Excluded root directory names (vault root only): ' +
                     ', '.join(plain_text(name) for name in report['root_excluded_dirs']) +
                     (' (' + str(report.get('pruned', 0)) + ' dir(s) skipped in this scan)' if show_pruned else '') + '.')
    root_error = report.get('root_error')
    error = report.get('error')
    has_depth_error = bool(error) and (not root_error or error != f'index-root.json: {root_error}')
    if has_depth_error:
        names = [*(report.get('kept') or []), *(() if root_error else report.get('root_kept') or [])]
        kept = [plain_text(name) for name in names if isinstance(name, str)]
        lines.append('index.json is invalid (' + plain_text(error) +
                     '); readable names' + (' and directories excluded by the last scan (' +
                                            ', '.join(kept) + ')' if kept else '') +
                     ' remain excluded from the index. Fix or delete the file.')
    if root_error:
        root_kept = [plain_text(name) for name in report.get('root_kept') or [] if isinstance(name, str)]
        lines.append('index-root.json is invalid (' + plain_text(root_error) +
                     '); readable names' + (' and root directories excluded by the last scan (' +
                                            ', '.join(root_kept) + ')' if root_kept else '') +
                     ' remain excluded from the index. Fix or delete the file.')
    return lines


def index_exclude_arguments(names, windows=None):
    """`--index-exclude-dir=NAME` arguments that pass every name exactly as it is when pasted.

    One quoted word per name, value attached with "=" so a leading dash is never an option:
    POSIX shells get shlex quoting (no $, backtick, quote or glob expansion), PowerShell (Windows,
    where doctor suggests `py -3`) single quotes with every kind of single quote doubled. A name
    index.json cannot hold (a control character, a slash, `.`/`..`, surrounding spaces) is left
    out: no command can list it."""
    import re
    import shlex
    windows = sys.platform == 'win32' if windows is None else windows
    words = []
    for name in names:
        if (not isinstance(name, str) or not name.strip() or name != name.strip() or len(name) > 255
                or '/' in name or '\\' in name or name in ('.', '..')
                or any(unicodedata.category(ch) == 'Cc' or ch in _BIDI_CONTROLS for ch in name)):
            continue
        word = '--index-exclude-dir=' + name
        if not windows:
            words.append(shlex.quote(word))
        elif re.fullmatch(r'[A-Za-z0-9_@%+=:,./-]+', word):
            words.append(word)
        else:
            words.append("'" + re.sub('[\'\u2018\u2019\u201a\u201b]', lambda match: match.group(0) * 2, word) + "'")
    return ' '.join(words)


def sensitive_review_lines(report, py_cmd):
    """Doctor line for top-level folders whose name looks private and that sync still indexes."""
    review = report.get('sensitive_review') if isinstance(report, dict) else None
    dirs = [entry for entry in (review or {}).get('dirs') or [] if isinstance(entry, dict) and entry.get('dir')]
    if not dirs:
        return []
    shown = ', '.join(plain_text(entry['dir']) + (' (' + str(entry['notes']) + ' note(s))' if entry.get('notes') else '')
                      for entry in dirs[:5])
    arguments = index_exclude_arguments([entry['dir'] for entry in dirs])
    line = ('Privacy (info): top-level folders whose names look private or financial are still indexed: ' + shown +
            (' and more folders' if len(dirs) > 5 or review.get('truncated') else '') + '.')
    if arguments:
        line += (' To exclude them from search and context: ' + py_cmd +
                 ' vesper.py preferences ' + arguments + ', then ' + py_cmd + ' vesper.py sync')
    return [line]


def env_override_lines(overrides):
    """Single-line summary of active allowlisted VESPER_* env overrides (#961)."""
    if not isinstance(overrides, dict) or not overrides:
        return []
    items = []
    for name, value in overrides.items():
        if not isinstance(name, str) or not name:
            continue
        short = name[len('VESPER_'):] if name.startswith('VESPER_') else name
        clean_name = plain_text(short)[:64]
        clean_value = plain_text(value)
        if len(clean_value) > 64:
            clean_value = clean_value[:61] + '...'
        items.append(clean_name + '=' + clean_value)
    if not items:
        return []
    return ['Environment overrides (info): ' + ', '.join(items) + '; these apply to this command; hook environments may differ.']


def megabytes(value):
    return '%.1f' % ((value or 0) / 1048576)


def rewrite_note(entry):
    """#168: the rewrite instruction, said only once the full text is safe in the archive."""
    if entry.get('backup') in ('written', 'exists'):
        return ' (full text backed up to archive: ' + str(entry.get('archive')) + '); rewrite the file within the limit.'
    if entry.get('backup') == 'planned':
        return '; run once without --dry-run to back up the full text to archive, then rewrite the file within the limit.'
    return '; rewrite the file within the limit.'


def pinned_overflow(count, source=None):
    """Doctor line for <!-- vesper:pin --> rules past their cap of half the rule room (#890)."""
    where = f' ({source})' if source else ''
    return (f'{count} pinned rule(s) do not fit in the opening budget{where} (info): pinned rules '
            'use at most half of the rule budget. Reduce the pin marker to the most essential items.')


def companion_opening_lines(opening):
    """Doctor lines for the companion opening report (#916, #932).

    A starved identity file is a warning the summary counts; a clipped Journal.md is information.
    """
    opening = opening if isinstance(opening, dict) else {}
    files = opening.get('files') if isinstance(opening.get('files'), dict) else {}
    lines = []
    if opening.get('status') == 'warn':
        ident = plain_text(opening.get('identity') or 'Core.md')
        ientry = files.get(opening.get('identity') or 'Core.md') or {}
        if ientry.get('omitted'):
            lines.append(f'{ident} does not fit at opening (warning): {ientry.get("chars", "?")} chars; '
                         f'the opening budget ({opening.get("budget")} chars) shows only a read pointer. '
                         'Rules.md, Session.md, and Threads.md take opening room first; shorten them '
                         'or review --companion-context-chars.')
        else:
            lines.append(f'{ident} is heavily clipped at opening (warning): only '
                         f'{ientry.get("source_chars", ientry.get("share", 0))} of {ientry.get("chars", "?")} chars fit '
                         f'(budget {opening.get("budget")} chars). Rules.md, Session.md, and Threads.md take opening '
                         'room first; shorten them or review the opening budget.')
    identity_name = opening.get('identity') or 'Core.md'
    identity_entry = files.get(identity_name)
    pinned = identity_entry.get('pinned_omitted') if isinstance(identity_entry, dict) else None
    if isinstance(pinned, int) and not isinstance(pinned, bool) and pinned > 0:
        lines.append(f'{pinned} pinned identity item(s) do not fit at opening '
                     f'({plain_text(identity_name)}, info): pinned identity items use at most 10% of the opening budget. '
                     'Shorten them, pin fewer items, or review --companion-context-chars.')
    journal_entry = files.get('Journal.md')
    if isinstance(journal_entry, dict) and (journal_entry.get('omitted') or
            (journal_entry.get('clipped') and journal_entry.get('share', 0) < 100)):
        if journal_entry.get('omitted'):
            lines.append(f'Journal.md does not fit at opening (info): latest entry is {journal_entry.get("chars", "?")} chars; '
                         'showing only a read pointer.')
        else:
            lines.append(f'Journal.md is clipped at opening (info): showing {journal_entry.get("share", 0)} of '
                         f'{journal_entry.get("chars", "?")} chars from the latest entry.')
    return lines


def doctor_sync_status(result):
    if 'sync_status' in result:
        return result['sync_status']
    health = result.get('hook-health.json')
    sync_info = health.get('sync') if isinstance(health, dict) else None
    return sync_info.get('status') if isinstance(sync_info, dict) else None


def damaged_file_lines(result):
    """One doctor line per damaged settings or state file: which file, why, and the way out."""
    lines = []
    for item in result.get('damaged_files') or []:
        if isinstance(item, dict) and isinstance(item.get('file'), str):
            where = 'in state folder: ' if item.get('location') == 'state' else ''
            lines.append('Damaged file: ' + where + plain_text(item['file']) + ' could not be read (' +
                         plain_text(str(item.get('reason') or 'unknown error')) + '). ' +
                         plain_text(str(item.get('repair') or '')))
    return lines


def parts_held_lines(result):
    """One doctor line per part .vesper-parts.json holds with a value this release cannot apply."""
    lines = []
    for entry in result.get('parts_held') or []:
        if isinstance(entry, dict) and isinstance(entry.get('name'), str):
            lines.append('Part setting: .vesper-parts.json has an unrecognized value for ' + plain_text(entry['name'])[:60] +
                         ' (' + plain_text(str(entry.get('value', '?')))[:60] +
                         '); the part stays inactive until set to "on" or "off".')
    return lines


def _rules_over_soft_cap(rules_opening):
    """True when main companion Rules.md exceeds GLOBAL_RULE_SOFT_CAP global rules."""
    if not isinstance(rules_opening, dict):
        return False
    if rules_opening.get('status') in ('off', 'preferences_invalid', 'context_off', 'no_rules', 'unavailable', 'stale'):
        return False
    count = rules_opening.get('global_rules')
    if not isinstance(count, int) or isinstance(count, bool):
        return False
    cap = rules_opening.get('global_rule_cap')
    if not isinstance(cap, int) or isinstance(cap, bool) or cap <= 0:
        from vesper.companion_meta import GLOBAL_RULE_SOFT_CAP
        cap = GLOBAL_RULE_SOFT_CAP
    return count > cap


def doctor_attention_count(result):
    """Count distinct actionable items needing user attention in a doctor report.

    Informational checks (unused clients, skipped Git check, backup advisory,
    knowledge freshness counts, receipt coverage, boundary hints) do not count.
    Every counted item prints its own line in the doctor --human report; a check
    that prints nothing (an 'unavailable' optional report) is not counted. The
    reverse holds for problem lines (a fault, a queued change waiting for a step, a
    feature that cannot run, a scheduled check that found something), so the summary
    never says "nothing to do" above one; '(bilgi)' advice and an optional new release
    stay uncounted.
    """
    if not isinstance(result, dict):
        return 0
    count = 0
    # The sync line and the unreadable-notes block (#964) report one fault: the last sync left
    # sources out. Either one is counted once, whichever sync (hook or CLI) recorded it.
    sync_fault = doctor_sync_status(result) in ('conflict', 'degraded', 'error') or bool(unreadable_notes_lines(result))
    if sync_fault:
        count += 1
    if missing_companion_lines(result.get('companion_sources')):
        count += 1  # missing Core.md and the like (#964): SessionStart cannot load them
    if privacy_spelling_count(result):
        count += 1  # the line names no note; `sync` does
    if result.get('hook-error.json'):
        count += 1
    if result.get('quarantined_hook_events'):
        count += 1
    if (result.get('pending_events') or 0) > 0:
        count += 1
    if isinstance(result.get('hook_paths'), dict) and result['hook_paths'].get('status') == 'stale':
        count += 1
    if isinstance(result.get('global_bridge_paths'), dict) and result['global_bridge_paths'].get('status') == 'stale':
        count += 1
    if isinstance(result.get('antigravity_pointer'), dict) and result['antigravity_pointer'].get('status') in ('legacy_paths', 'manual_cleanup'):
        count += 1
    if isinstance(result.get('omp_global_hook'), dict) and result['omp_global_hook'].get('stale'):
        count += 1
    count += len(result.get('katman', {}).get('degisen_yonetilen', []))
    if result.get('skill_conflicts'):
        count += 1
    if result.get('instruction_conflicts'):
        count += 1
    if result.get('receipt_view_conflicts'):
        count += 1
    if result.get('exclusions_error'):
        count += 1
    count += len(damaged_file_lines(result))
    count += len(parts_held_lines(result))
    hygiene = result.get('companion_hygiene') if isinstance(result.get('companion_hygiene'), dict) else {}
    over_limit = _companion_hygiene_entries(hygiene)  # one printed line each
    if over_limit:
        count += len(over_limit)
    elif hygiene.get('status') == 'unavailable':
        count += 1
    rules_opening = result.get('companion_rules_opening') if isinstance(result.get('companion_rules_opening'), dict) else {}
    if rules_opening.get('status') in ('clipped', 'stale'):
        count += 1
    if _rules_over_soft_cap(rules_opening):
        count += 1
    for proj in rules_opening.get('project_rules') or []:
        if isinstance(proj, dict) and proj.get('status') in ('clipped', 'stale'):
            count += 1
    opening = result.get('companion_opening') if isinstance(result.get('companion_opening'), dict) else {}
    if opening.get('status') == 'warn':
        count += 1  # the starved identity line; a clipped Journal.md line is '(bilgi)'
    tc = result.get('task_completion') if isinstance(result.get('task_completion'), dict) else {}
    if tc.get('strict_issue_count') or tc.get('error'):
        count += 1
    val = result.get('validity') if isinstance(result.get('validity'), dict) else {}
    if val.get('ignored_rejection_count') or val.get('error'):
        count += 1
    scopes = result.get('project_scopes') if isinstance(result.get('project_scopes'), dict) else {}
    if scopes.get('status') in ('error', 'warning'):
        count += 1
    if isinstance(result.get('updates'), dict) and result['updates'].get('status') == 'recovery_required':
        count += 1
    ctx_fill = result.get('context_fill') if isinstance(result.get('context_fill'), dict) else {}
    if ctx_fill.get('status') == 'invalid':
        count += 1
    jev = result.get('jev') if isinstance(result.get('jev'), dict) else {}
    if jev.get('config_valid') is False:
        count += 1
    if jev.get('mode', 'off') != 'off' and jev.get('context_mode_notice'):
        count += 1  # automatic context is on but cannot run in this context_mode
    kf = result.get('knowledge_freshness') if isinstance(result.get('knowledge_freshness'), dict) else {}
    if kf.get('status') == 'unavailable':
        count += 1
    references = result.get('instruction_references') if isinstance(result.get('instruction_references'), dict) else {}
    if references.get('status') == 'unavailable' or references.get('dead_count'):
        count += 1
    supersedes = result.get('supersedes') if isinstance(result.get('supersedes'), dict) else {}
    if supersedes.get('dead_count'):
        count += 1
    parallel = result.get('parallel_sessions') if isinstance(result.get('parallel_sessions'), dict) else {}
    if parallel.get('valid') is False:
        count += 1
    dedupe = result.get('context_dedupe') if isinstance(result.get('context_dedupe'), dict) else {}
    if dedupe.get('valid') is False:
        count += 1
    index_scope = result.get('index_exclusions') if isinstance(result.get('index_exclusions'), dict) else {}
    if index_scope.get('status') == 'unavailable' or index_scope.get('error'):
        count += 1
    if state_location_lines(result.get('state_location')):
        count += 1
    rle = result.get('receipt_line_endings') if isinstance(result.get('receipt_line_endings'), dict) else {}
    if rle.get('status') == 'warning':
        count += 1
    tracked = result.get('tracked_machine_files') if isinstance(result.get('tracked_machine_files'), dict) else {}
    if tracked.get('status') in ('warning', 'unavailable'):
        count += 1
    if count == 0 and result.get('status') in ('needs_attention', 'pending'):
        count = 1
    return count


_HOOK_FILE_CLIENTS = {
    '.claude/settings.local.json': 'claude',
    '.codex/hooks.json': 'codex',
    '.agents/hooks.json': 'antigravity',
    '.kiro/hooks/vesper.json': 'kiro',
}


def _client_detail_notes(details):
    """Collect explicit error/warning text from a lifecycle entry, if present."""
    notes = []
    for key in ('error', 'warning'):
        value = details.get(key)
        if isinstance(value, str):
            stripped = value.strip()
            if stripped:
                notes.append(plain_text(stripped))
        elif value is True:
            notes.append('error' if key == 'error' else 'warning')
        elif value and not isinstance(value, bool):
            notes.append(plain_text(value))
    for key in ('errors', 'warnings'):
        items = details.get(key)
        if isinstance(items, (list, tuple)):
            for item in items:
                if isinstance(item, str):
                    stripped = item.strip()
                    if stripped:
                        notes.append(plain_text(stripped))
                elif item and not isinstance(item, bool):
                    notes.append(plain_text(item))
        elif isinstance(items, str):
            stripped = items.strip()
            if stripped:
                notes.append(plain_text(stripped))
    return list(dict.fromkeys(notes))


def _client_doctor_issues(result):
    """Map client names to active hook/config warnings reported elsewhere in doctor."""
    issues = {}

    def add(client, reason):
        if isinstance(client, str) and client:
            bucket = issues.setdefault(client, [])
            if reason not in bucket:
                bucket.append(reason)

    hook_error = result.get('hook-error.json')
    if isinstance(hook_error, dict):
        client = hook_error.get('harness') or hook_error.get('client')
        err = hook_error.get('error') or hook_error.get('message')
        if isinstance(err, str):
            err = err.strip()
        add(client, 'hook error: ' + plain_text(err) if err else 'hook error')

    paths = result.get('hook_paths')
    if isinstance(paths, dict) and paths.get('status') == 'stale':
        stale_rows = paths.get('stale')
        if isinstance(stale_rows, (list, tuple)):
            for row in stale_rows:
                if isinstance(row, dict):
                    client = _HOOK_FILE_CLIENTS.get(row.get('file'))
                    if client:
                        add(client, 'hook file unreadable' if row.get('reason') == 'unreadable' else 'stale hook path')

    bridges = result.get('global_bridge_paths')
    if isinstance(bridges, dict) and bridges.get('status') == 'stale':
        stale_bridges = bridges.get('stale')
        if isinstance(stale_bridges, (list, tuple)):
            for row in stale_bridges:
                if isinstance(row, dict):
                    add(row.get('harness'), 'stale global bridge path')

    pointer = result.get('antigravity_pointer')
    if isinstance(pointer, dict) and pointer.get('status') in ('legacy_paths', 'manual_cleanup'):
        add('antigravity', 'stale GEMINI.md block' if pointer['status'] == 'legacy_paths'
            else 'GEMINI.md requires manual cleanup')

    omp_hook = result.get('omp_global_hook')
    if isinstance(omp_hook, dict):
        omp_error = omp_hook.get('error')
        if isinstance(omp_error, str):
            omp_error = omp_error.strip()
        if omp_hook.get('stale') is True:
            add('omp', 'stale global hook copy')
        elif omp_error and not isinstance(omp_error, bool):
            add('omp', 'could not check global hook: ' + plain_text(omp_error))

    cov = result.get('receipt_coverage')
    hermes_missing = cov.get('hermes_without_terminal') if isinstance(cov, dict) else None
    if type(hermes_missing) is int and hermes_missing > 0:
        add('hermes', 'missing closing signal')

    if result.get('hermes_module_current') is False:
        add('hermes', 'registered Hermes gateway may have started with an older Vesper module: restart the gateway if running')

    local_context = result.get('hermes_local_context')
    if isinstance(local_context, dict) and local_context.get('enabled') is False:
        add('hermes', 'local CLI/TUI auto context is off: this Hermes revision may not be supported; messaging channels are unaffected')

    return issues


def lifecycle_lines(result):
    """Doctor lines for client lifecycle; collapse idle never-seen clients into one summary line (#962)."""
    lifecycle = result.get('lifecycle')
    if not isinstance(lifecycle, dict) or not lifecycle:
        return []
    doctor_issues = _client_doctor_issues(result)
    status_labels = {
        'observed_metadata': 'events observed',
        'never_seen': 'no session observed yet',
        'error': 'error',
        'warning': 'warning',
        'needs_attention': 'needs attention',
    }
    lines = []
    unused = []
    for name, raw_details in lifecycle.items():
        label = plain_text(name)
        details = raw_details if isinstance(raw_details, dict) else {}
        client_status = details.get('status')
        if not isinstance(client_status, str) or not client_status:
            client_status = 'never_seen'
        detail_notes = _client_detail_notes(details)
        extra_notes = [note for note in doctor_issues.get(name, ()) if note not in detail_notes]
        notes = detail_notes + extra_notes
        events = details.get('events')
        has_events = isinstance(events, (list, tuple)) and any(events)
        if client_status == 'never_seen' and not notes and not has_events:
            unused.append(label)
            continue
        state_text = status_labels.get(client_status, plain_text(client_status))
        if notes:
            lines.append(label + ': ' + state_text + ' (' + '; '.join(notes) + ')')
        else:
            lines.append(label + ': ' + state_text)
    if unused:
        lines.append('Clients with no session observed yet: ' + ', '.join(unused) + ' (' + str(len(unused)) + ')')
    return lines


def _companion_hygiene_entries(hygiene):
    """(label, file name, size entry, is_project) for every over-limit companion file (#922).

    over_limit names root files bare and project files as '<directory>/<name>'. Each listed
    name gives exactly one entry, in that order, so the summary count and the printed lines
    agree; a name without a size reading gets an empty entry instead of being dropped.
    """
    if not isinstance(hygiene, dict):
        return []
    files = hygiene.get('files') if isinstance(hygiene.get('files'), dict) else {}
    project_files = {}
    for proj in hygiene.get('projects') or []:
        if isinstance(proj, dict) and isinstance(proj.get('directory'), str) and isinstance(proj.get('files'), dict):
            for name, entry in proj['files'].items():
                project_files[proj['directory'] + '/' + str(name)] = entry
    entries = []
    for name in dict.fromkeys(name for name in hygiene.get('over_limit') or [] if isinstance(name, str)):
        project = '/' in name
        entry = project_files.get(name) if project else files.get(name)
        entries.append((name, name.rsplit('/', 1)[-1], entry if isinstance(entry, dict) else {}, project))
    return entries


def unreadable_note_reason(reason):
    """Map sync warning reasons to plain, actionable English for doctor --human (#964)."""
    raw = str(reason or '').strip()
    low = raw.lower()
    if not raw:
        return 'unreadable or could not be parsed'
    if 'unterminated frontmatter' in low:
        return "frontmatter '---' is not closed; add a closing '---' line"
    if 'not valid utf-8' in low or ('utf-8' in low and any(tok in low for tok in ('codec', 'decode', 'invalid', 'surrogate'))):
        return 'not valid UTF-8 (e.g. UTF-16/Windows-1254); re-save the note as UTF-8'
    if 'unsupported yaml metadata' in low:
        return 'unsupported or malformed YAML frontmatter; simplify to plain YAML or JSON'
    if 'frontmatter must be an object' in low:
        return 'frontmatter is not a valid object; check the fields'
    if 'unresolved git conflict markers' in low:
        return 'unresolved git conflict markers (<<<<<<< / ======= / >>>>>>>); finish the merge'
    if low.startswith('nested ') and 'top-level frontmatter' in low:
        parts = raw.split()
        field = plain_text(parts[1]) if len(parts) > 1 else 'field'
        return f"nested '{field}' field in frontmatter is invalid; move it to top level"
    if 'invalid visibility' in low:
        return 'invalid visibility value; use public, internal, or private'
    if 'positive revision required' in low:
        return 'invalid revision value; must be an integer between 1 and 9007199254740991'
    if 'facts must be an object' in low:
        return 'invalid facts field; must be a key-value object'
    if low.endswith(' must be a string'):
        field = plain_text(raw[:-len(' must be a string')].strip())
        return f"invalid '{field}' field; must be a string"
    if 'inference validity must be current or rejected' in low:
        return 'invalid validity value; must be current or rejected'
    if 'rejected_reason required for rejected validity' in low:
        return 'missing rejected_reason for validity: rejected'
    if 'rejected_at must be an iso date' in low:
        return 'invalid rejected_at date; use YYYY-MM-DD'
    if 'supersedes must contain record ids' in low or 'record cannot supersede itself' in low:
        return 'invalid supersedes field; check note IDs'
    if 'workspace_readers must be distinct' in low:
        return 'invalid workspace_readers field'
    if 'record id required' in low:
        return 'invalid id field; must be a non-empty string'
    if 'task has embedded frontmatter' in low:
        return "task body contains a second '---' frontmatter block; fix it"
    if low.startswith('file sync conflict copy'):
        return 'sync conflict copy; compare with the original note and delete one'
    if low.startswith('file sync copy of a receipt'):
        return 'sync conflict copy of a receipt; compare with the original and delete the copy'
    if 'symlink source rejected' in low:
        return 'symlinks are not indexed; use the real file'
    if 'source outside vault' in low or 'source missing or outside vault' in low:
        return 'file is missing or outside the vault'
    if 'source changed while scanning' in low:
        return 'changed while scanning; retry with vesper.py sync'
    if 'source too large to index' in low or 'record too large to store' in low:
        return 'file is too large to index; split it or move it outside the vault'
    if 'frontmatter nested too deeply' in low or 'record nested too deeply' in low:
        return 'frontmatter is nested too deeply; simplify it'
    if 'file name is not valid utf-8' in low:
        return 'file name is not valid UTF-8; rename the file'
    if 'lone surrogate escape' in low:
        return 'invalid surrogate escape in frontmatter (e.g. \\ud800); use the literal character'
    if 'invalid daily layout' in low:
        return '.vesper-daily-layout.json is invalid; fix the file'
    if 'state regression detected' in low:
        return 'state timestamp is in the future; run vesper.py sync --full'
    if any(tok in low for tok in ('expecting property name', 'expecting value', "expecting ','", "expecting ':'",
                                  'unterminated string', 'extra data', 'invalid control character')):
        return 'malformed JSON frontmatter; fix the syntax'
    if 'permission denied' in low or 'errno 13' in low or 'access is denied' in low:
        return 'file could not be read (permission denied)'
    if 'unreadable or invalid source' in low:
        return 'note could not be read or parsed; details: vesper.py sync --json'
    fallback = plain_text(raw)
    return fallback[:117] + '...' if len(fallback) > 120 else fallback


def unreadable_notes_lines(result):
    """Doctor lines for unreadable/warning notes from sync health (#964)."""
    sw = result.get('sync_warnings')
    if isinstance(sw, dict) and ('warnings' in sw or 'count' in sw):
        items = [w for w in (sw.get('warnings') or []) if isinstance(w, dict)]
        raw_count = sw.get('count')
        count = max(raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else 0, len(items))
    else:
        health = result.get('hook-health.json')
        sync_data = health.get('sync') if isinstance(health, dict) else None
        raw = sync_data.get('warnings') if isinstance(sync_data, dict) else None
        items = [
            w for w in (raw or [])
            if isinstance(w, dict)
            and not str(w.get('reason', '')).startswith('possible file sync copy')
            and w.get('kind') not in ('missing_receipt_source', 'receipt_view', 'privacy_frontmatter')
            and w.get('reason') not in ('manual receipt view edit preserved', 'untracked receipt view preserved')
        ]
        count = len(items)
    if not count:
        return []
    limit = 5
    lines = ['Unreadable or unindexed notes (' + str(count) + '):']
    for item in items[:limit]:
        src = plain_text(item.get('source', '?'))
        if len(src) > 160:
            src = src[:157] + '...'
        lines.append('  - ' + src + ': ' + unreadable_note_reason(item.get('reason')))
    shown = min(limit, len(items))
    if count > shown:
        lines.append('  +' + str(count - shown) + ' more note(s) (details: --json).')
    lines.append('These notes stay out of the index and context until fixed. Details: --json.')
    return lines


def missing_companion_lines(report):
    """Doctor lines for missing expected companion files (#964)."""
    if not isinstance(report, dict):
        return []
    status = report.get('status')
    if status == 'ambiguous_directory':
        return ['Memory (companion) folder is ambiguous: multiple companion folders found; clarify which folder to use.']
    if status == 'unavailable':
        return ['Memory (companion) files could not be checked (' + plain_text(report.get('error', 'unknown error')) + ').']
    missing = [name for name in (report.get('missing') or []) if isinstance(name, str) and name.strip()]
    if not missing:
        return []
    identity_missing = bool(report.get('identity_missing'))
    shown = []
    for name in missing:
        if name == 'Core.md' and identity_missing and 'Soul.md' not in missing:
            shown.append('Core.md (or Soul.md)')
        else:
            shown.append(plain_text(name))
    directory = report.get('directory')
    where = ' (' + plain_text(directory) + ')' if directory else ''
    return ['Missing memory (companion) files' + where + ': ' + ', '.join(shown) +
            '. Session start cannot load these files; restore from backup or recreate them.']


def update_conflict_text(message):
    """Human-readable installer conflict summary: every blocked file and the next step (#995)."""
    if not isinstance(message, str) or not message.startswith(('Reinstall conflict', 'Unmanaged file conflict')):
        return None
    rows, unmanaged = [], False
    for part in message.split('. Nothing was changed', 1)[0].split('; '):
        if part.startswith('Reinstall conflict: managed file changed ') and part.endswith(')'):
            path, _, case = part[len('Reinstall conflict: managed file changed '):-1].rpartition(' (')
            rows.append('  - ' + plain_text(path) + (' (deleted)' if case == 'deleted' else ' (modified)'))
        elif part.startswith('Unmanaged file conflict '):
            unmanaged = True
            rows.append('  - ' + plain_text(part[len('Unmanaged file conflict '):]) + ' (not in install manifest)')
        else:
            return None
    lines = ['Update stopped; nothing in the vault was changed. Files differing from the installed version:', *rows,
             'If you added custom text to a skill, move it to .agents/skills-local/<skill-name>.md; '
             'run vesper.py doctor --verbose to see which lines were added. '
             'Once all managed files match the installed version, rerun the update.']
    if unmanaged:
        lines.append('Move unmanaged files outside the vault; the update will install its own copy in place.')
    return '\n'.join(lines)


def learning_review_line(review):
    return (f"Reviewed {review['reviewed']} receipts from the last 7 days. "
            f"Learned line missing in {review['missing_label']} receipt(s), empty in {review['empty_label']}. "
            f"{review['pending']} distinct learning claim(s) not yet linked to a concept note.")


def _doctor_actionable_lines(result, py_cmd):
    """Concise, actionable issue lines matching doctor_attention_count() for the compact health card."""
    issues = []
    if not isinstance(result, dict):
        return issues
    issues += damaged_file_lines(result)
    issues += parts_held_lines(result)
    if (result.get('pending_events') or 0) > 0:
        issues.append(f"{result['pending_events']} pending session event(s) → {py_cmd} vesper.py sync")
    if result.get('quarantined_hook_events'):
        issues.append(f"{result['quarantined_hook_events']} malformed hook event(s) quarantined (state/hook-queue/*.invalid)")
    if result.get('hook-error.json'):
        issues.append('Error recorded on last hook run → details: --verbose')
    sync_bad = doctor_sync_status(result) in ('conflict', 'degraded', 'error')
    unreadable = unreadable_notes_lines(result)
    if unreadable:
        issues.append(unreadable[0] + f" → {py_cmd} vesper.py sync")
    elif sync_bad:
        issues.append(f"Source sync issue detected → {py_cmd} vesper.py sync")
    privacy_spellings = privacy_spelling_count(result)
    if privacy_spellings:
        issues.append(f"{privacy_spellings} note(s) use non-standard privacy spelling → {py_cmd} vesper.py sync")
    issues += missing_companion_lines(result.get('companion_sources'))
    if isinstance(result.get('hook_paths'), dict) and result['hook_paths'].get('status') == 'stale':
        issues.append(f"Hook paths point to another install → {py_cmd} vesper.py hook-reconcile")
    if isinstance(result.get('global_bridge_paths'), dict) and result['global_bridge_paths'].get('status') == 'stale':
        issues.append('Global bridge paths point to an old install → run bridge --install')
    pointer = result.get('antigravity_pointer') or {}
    if pointer.get('status') in ('legacy_paths', 'manual_cleanup'):
        issues.append('Legacy bridge block found in Antigravity GEMINI.md → details: --verbose')
    omp_global = result.get('omp_global_hook') or {}
    if omp_global.get('stale'):
        issues.append('Global OMP hook copy is outdated')
    for row in result.get('katman', {}).get('degisen_yonetilen', []):
        reason = {'deleted': 'deleted', 'unreadable': 'unreadable'}.get(row.get('reason'), 'modified')
        issues.append(f"Managed file {reason}: {plain_text(row.get('path'))}")
    if result.get('skill_conflicts'):
        joined = ', '.join(plain_text(x) for x in result['skill_conflicts'])
        issues.append(f"Skill copies diverged: {joined}")
    if result.get('instruction_conflicts'):
        issues.append('Instruction file contains legacy V2 compiler wording → details: --verbose')
    if result.get('receipt_view_conflicts'):
        issues.append(f"Receipt view conflict → {py_cmd} vesper.py sync --recover-views")
    if result.get('exclusions_error'):
        issues.append('Invalid .vesper-exclusions.json: ' + plain_text(result['exclusions_error']))
    hygiene = result.get('companion_hygiene') if isinstance(result.get('companion_hygiene'), dict) else {}
    over_limit = _companion_hygiene_entries(hygiene)
    for label, _, entry, project in over_limit:
        sized = isinstance(entry.get('chars'), int) and isinstance(entry.get('limit'), int)
        size_txt = f" ({entry['chars']}/{entry['limit']} chars)" if sized else ''
        action = 'move older entries to an archive note' if project else f"{py_cmd} vesper.py companion-compact"
        issues.append(f"Memory limit exceeded: {plain_text(label)}{size_txt} → {action}")
    if not over_limit and hygiene.get('status') == 'unavailable':
        issues.append('Memory hygiene could not be measured')
    rules_opening = result.get('companion_rules_opening') if isinstance(result.get('companion_rules_opening'), dict) else {}
    if rules_opening.get('status') == 'clipped':
        issues.append('Rules.md is clipped at opening → move details to Rules-Detail.md')
    elif rules_opening.get('status') == 'stale':
        issues.append(f"Rules.md source verification is stale → {py_cmd} vesper.py sync")
    if _rules_over_soft_cap(rules_opening):
        g_count = rules_opening['global_rules']
        cap = rules_opening.get('global_rule_cap')
        if not isinstance(cap, int) or isinstance(cap, bool) or cap <= 0:
            from vesper.companion_meta import GLOBAL_RULE_SOFT_CAP
            cap = GLOBAL_RULE_SOFT_CAP
        issues.append(f"Rules.md has {g_count} global rules (soft cap {cap}) → merge or move project rules to projects/<project>/Rules.md")
    for proj in rules_opening.get('project_rules') or []:
        if isinstance(proj, dict) and proj.get('status') in ('clipped', 'stale'):
            src = plain_text(proj.get('source') or proj.get('project') or 'Rules.md')
            issues.append(f"Project {src} is clipped/stale at opening → details: --verbose")
    opening = result.get('companion_opening') if isinstance(result.get('companion_opening'), dict) else {}
    if opening.get('status') == 'warn':
        issues.append('Session opening budget is tight for identity files → increase --companion-context-chars')
    tc = result.get('task_completion') if isinstance(result.get('task_completion'), dict) else {}
    if tc.get('strict_issue_count') or tc.get('error'):
        issues.append(f"Task completion check issue ({tc.get('strict_issue_count', 'error')})")
    val = result.get('validity') if isinstance(result.get('validity'), dict) else {}
    if val.get('ignored_rejection_count') or val.get('error'):
        issues.append(f"Note validity check issue ({val.get('ignored_rejection_count', 'error')})")
    scopes = result.get('project_scopes') if isinstance(result.get('project_scopes'), dict) else {}
    if scopes.get('status') in ('error', 'warning'):
        issues.append(f"Project scopes (.vesper-projects.json) need review → {py_cmd} vesper.py project-scope prune")
    ctx_fill = result.get('context_fill') if isinstance(result.get('context_fill'), dict) else {}
    if ctx_fill.get('status') == 'invalid':
        issues.append('Context-fill setting is invalid')
    jev = result.get('jev') if isinstance(result.get('jev'), dict) else {}
    if jev.get('config_valid') is False:
        issues.append('Jev config file (jev.json) is invalid')
    if jev.get('mode', 'off') != 'off' and jev.get('context_mode_notice'):
        issues.append(f"Jev auto context requires context_mode=turn → {py_cmd} vesper.py preferences --context-mode turn")
    kf = result.get('knowledge_freshness') if isinstance(result.get('knowledge_freshness'), dict) else {}
    if kf.get('status') == 'unavailable':
        issues.append('Knowledge freshness could not be measured')
    references = result.get('instruction_references') if isinstance(result.get('instruction_references'), dict) else {}
    if references.get('dead_count'):
        issues.append(f"{references['dead_count']} broken link(s) in instruction/skill files → details: --verbose")
    elif references.get('status') == 'unavailable':
        issues.append('Instruction reference audit could not finish')
    supersedes = result.get('supersedes') if isinstance(result.get('supersedes'), dict) else {}
    if supersedes.get('dead_count'):
        issues.append(f"{supersedes['dead_count']} supersedes reference(s) retire no note → details: --verbose")
    parallel = result.get('parallel_sessions') if isinstance(result.get('parallel_sessions'), dict) else {}
    if parallel.get('valid') is False:
        issues.append('Invalid parallel-sessions.json')
    dedupe = result.get('context_dedupe') if isinstance(result.get('context_dedupe'), dict) else {}
    if dedupe.get('valid') is False:
        issues.append('Invalid context-dedupe.json')
    index_scope = result.get('index_exclusions') if isinstance(result.get('index_exclusions'), dict) else {}
    if index_scope.get('status') == 'unavailable' or index_scope.get('error'):
        issues.append('Index scope could not be checked')
    for loc_line in state_location_lines(result.get('state_location')):
        issues.append(loc_line)
    rle = result.get('receipt_line_endings') if isinstance(result.get('receipt_line_endings'), dict) else {}
    if rle.get('status') == 'warning':
        issues.append('Git core.autocrlf=true: add "receipts/** -text" to .gitattributes')
    tracked = result.get('tracked_machine_files') if isinstance(result.get('tracked_machine_files'), dict) else {}
    if tracked.get('status') == 'warning':
        issues.append('Git tracks machine-local install files (exclude via .gitignore)')
    elif tracked.get('status') == 'unavailable':
        issues.append('Git install-file check could not finish')
    return issues


def human_result(result, command, installed_version=None, *, verbose=False, vault_name=None, elapsed_ms=None, use_color=False):
    status = result.get('status', '')
    if result.get('error'):
        if command == 'update' and update_conflict_text(result.get('message')):
            return update_conflict_text(result['message'])
        result = with_recovery_hint(result)
        return ('Operation failed: ' + str(result.get('message', result['error'])) +
                ('\n' + ascii_text(result['hint']) if result.get('hint') else ''))
    if command == 'learn' and 'pending' in result:
        lines = [learning_review_line(result)]
        for item in result['items']:
            lines.append(f"{item['occurrences']} occurrence(s), {item['session_count']} known session(s). "
                         + plain_text(item['source']))
        for source in result['missing_sources']:
            lines.append('Unlabeled entry. ' + plain_text(source))
        if result['truncated']:
            lines.append('Review or displayed list is truncated.')
        if result.get('next_step'):
            lines.append(plain_text(result['next_step']))
        return '\n'.join(lines)
    if command == 'hook-reconcile':
        status = result.get('status')
        if status in ('ok', 'noop'):
            return 'Hook paths are already up to date; no files were modified.'
        if status == 'not_installed':
            return 'No installed hook files found in this vault.'
        lines = ['Hook reconciliation complete: ' + str(len(result.get('files', []))) + ' file(s) updated (' +
                 str(result.get('reconciled_count', 0)) + ' hook command(s) adapted to this machine).']
        for entry in result.get('files', []):
            lines.append('- ' + entry['file'] + ' (backup: ' + entry.get('backup', '') + ', ' +
                         str(entry.get('reconciled', 0)) + ' hook(s) updated)')
            for change in entry.get('changes', []):
                lines.append('  * ' + change['event'] + ':')
                lines.append('    Old: ' + plain_text(change.get('old_summary', change.get('old_command', ''))[:80]))
                lines.append('    New: ' + plain_text(change.get('new_summary', change.get('new_command', ''))[:80]))
        lines.append('Old commands were replaced with this machine\'s Python and vault paths.')
        return '\n'.join(lines)
    if command == 'triage':
        try:
            from vesper.triage import format_human
            return format_human(result)
        except Exception:
            return json.dumps(result, ensure_ascii=False, indent=2)
    if command == 'audit':
        try:
            from vesper.audit import format_audit_human
            return format_audit_human(result)
        except Exception:
            return json.dumps(result, ensure_ascii=False, indent=2)
    if command == 'jev':
        features = result.get('features', {})
        provider = result.get('provider')
        lines = ['Jev: ' + jev_mode(result.get('mode'), provider) +
                 (' (saved: ' + jev_mode(result.get('saved_mode'), provider) + ')'
                  if result.get('kill_switch') else ''),
                 'Features: ' + (', '.join(name + ' ' + ('on' if value else 'off')
                                           for name, value in features.items()) or 'none')]
        if result.get('provider') == 'laya':
            lines += ['Provider: laya (local, model ' + ascii_text(result.get('laya', {}).get('model')) + ')',
                      'Key: not required' + (' (LAYA_API_KEY set)' if result.get('key_present') else '')]
        elif provider == 'openrouter':
            lines += ['Provider: openrouter (OpenRouter Decisions API, alpha; model ' +
                      ascii_text(result.get('openrouter', {}).get('model')) + ')',
                      'Key (OPENROUTER_API_KEY): ' + ('present' if result.get('key_present') else 'missing')]
        elif provider == 'google' and result.get('google'):
            lines += ['Provider: google (Gemini Decisions API, v1beta; model ' +
                      ascii_text(result.get('google', {}).get('model')) + ')',
                      'Key (GEMINI_API_KEY): ' + ('present' if result.get('key_present') else 'missing')]
        elif provider == 'openai' and result.get('openai'):
            lines += ['Provider: openai (OpenAI Decisions API; model ' +
                      ascii_text(result.get('openai', {}).get('model')) + ')',
                      'Key (OPENAI_API_KEY): ' + ('present' if result.get('key_present') else 'missing')]
        elif provider and isinstance(result.get(provider), dict) and result.get('key_variable'):
            lines += ['Provider: ' + ascii_text(provider) + ' (model ' + ascii_text(result[provider].get('model')) + ')',
                      'Endpoint: ' + ascii_text(result[provider].get('endpoint') or 'none'),
                      'Key (' + ascii_text(result['key_variable']) + '): ' + ('present' if result.get('key_present') else 'missing')]
        elif provider == 'vercel' and result.get('key_variable'):
            lines += ['Provider: vercel',
                      'Key (' + ascii_text(result['key_variable']) + '): ' + ('present' if result.get('key_present') else 'missing')]
        else:
            lines.append('Key: ' + ('present' if result.get('key_present') else 'missing'))
        lines += ['Kill switch: ' + ('on' if result.get('kill_switch') else 'off') +
                  (' (shell only: BEYIN_JEV_DISABLE=1 disables only processes that inherit it)'
                   if result.get('kill_switch_source') == 'env' else ''),
                  'Last 24h: ' + str(result.get('last_24h', {}).get('calls', 0)) + ' call(s)']
        if result.get('config_issue') == 'provider_not_chosen':
            lines.append('Provider in jev.json is not explicitly selected (leftover name); Jev stays off until chosen.'
                         ' To select: jev shadow --provider <name>')
        elif result.get('config_issue') == 'credential_in_setting':
            lines.append('jev.json contains a credential in an endpoint or model name. Remove it and keep keys only in environment variables.')
        elif not result.get('config_valid', True):
            lines.append('Configuration file is invalid; fix jev.json manually.')
        return '\n'.join(lines + jev_lines(result))
    if command == 'jev-audit':
        audit = result.get('audit', {})
        lines = ['Jev auto_context audit: ' + ('on' if audit.get('enabled') else 'off'),
                 'Config file: ' + result.get('path', '?'),
                 'Log file: ' + result.get('log_path', '?'),
                 'Note scores: ' + ('included' if audit.get('include_scores') else 'excluded'),
                 'Topical score: ' + ('included' if audit.get('include_topical') else 'excluded')]
        if result.get('changed'):
            lines.insert(0, 'Jev auto_context audit ' + ('enabled' if audit.get('enabled') else 'disabled'))
        return '\n'.join(lines)
    if command == 'preferences':
        prefs = result['preferences']
        lines = ['Auto sync: ' + ('on' if prefs['auto_sync'] else 'off'),
                 'Sync interval: ' + str(prefs['interval_minutes']) + ' minutes (0 = every event)',
                 'Auto context: ' + prefs['context_mode'],
                 'Context limit: ' + str(prefs['context_chars']) + ' chars',
                 'Secret filter: ' + ('on' if prefs['secret_filter'] else 'off (CLI note/task/receipt/checkpoint writes reject detected secrets; web capture and ingest-server are outside this scope)'),
                 'Update notifications: ' + ('on' if result.get('update_notifications', {}).get('effective') else 'off'),
                 'Project session-start context: ' + ('on' if result.get('project_context') == 'on' else 'off')]
        if result.get('note_language'):
            lines.append('Note language: ' + plain_text(result['note_language']))
        if result.get('daily_layout') == 'off':
            lines.append('Daily layout: off (receipt views disabled)')
        elif result.get('daily_layout') in ('flat', 'v3'):
            layout = result['daily_layout']
            lines.append('Daily layout: ' + layout + ' (' +
                         ('daily/YYYY-MM-DD.md' if layout == 'flat' else 'daily/v3/YYYY-MM-DD.md') + ')')
        if result.get('person_template') in ('seed', 'off'):
            lines.append('Person template: ' + ('auto (seed)' if result['person_template'] == 'seed' else 'off'))
        opening = (result.get('companion_context') or {}).get('context_chars')
        if opening is not None:
            lines.append('Session-start memory context: ' + (str(opening) + ' chars' if opening else 'matches context limit'))
        if result.get('companion_context_notice'):
            lines.append(result['companion_context_notice'])
        for name, value in (result.get('companion_limits') or {}).items():
            lines.append('Memory file limit, ' + name + ': ' + (str(value) + ' chars' if value else 'off'))
        hygiene = result.get('hygiene') or {}
        if hygiene:
            lines.append('Hygiene signals (off by default): word-cap warning ' +
                         ('on (' + str(hygiene.get('max_words')) + ' words)' if hygiene.get('word_cap_warning') else 'off') +
                         ', folder questions ' + ('on' if hygiene.get('folder_questions') else 'off') +
                         ', promotion report ' + ('on' if hygiene.get('promotion') else 'off'))
        if result.get('hygiene_notice'):
            lines.append(result['hygiene_notice'])
        inbox = result.get('inbox_report') or {}
        if inbox:
            lines.append('Inbox report (off by default): ' +
                         ('on (' + str(inbox.get('max_items')) + ' notes / ' + str(inbox.get('max_days')) + ' days; ' +
                          ('folders: ' + ', '.join(plain_text(name) for name in inbox['folders'])
                           if inbox.get('folders') else 'detected by folder name') + ')'
                          if inbox.get('enabled') else 'off'))
        if result.get('inbox_report_notice'):
            lines.append(result['inbox_report_notice'])
        if result.get('parallel_sessions'):
            lines.append('Parallel session notice: ' + ('on' if result['parallel_sessions'] == 'on' else 'off'))
        if result.get('parallel_sessions_notice'):
            lines.append(result['parallel_sessions_notice'])
        if result.get('context_dedupe'):
            lines.append('In-session dedupe: ' + ('on' if result['context_dedupe'] == 'on' else 'off'))
        if result.get('context_dedupe_notice'):
            lines.append(result['context_dedupe_notice'])
        if result.get('context_share'):
            lines.append('Context budget share: ' + ascii_text(result['context_share']))
        if result.get('context_share_notice'):
            lines.append(result['context_share_notice'])
        if result.get('session_goal'):
            lines.append('Session goal: ' + ('on' if result['session_goal'] == 'on' else 'off'))
        if result.get('receipt_notice'):
            lines.append('Receipt reminder: ' + ('on' if result['receipt_notice'] == 'on' else 'off'))
        ctx_fill = result.get('context_fill')
        if isinstance(ctx_fill, dict):
            lines.append('Context-fill reminder: ' +
                         ('on (first ' + str(ctx_fill.get('first_threshold', 150000)) +
                          ', repeat ' + str(ctx_fill.get('repeat_threshold', 75000)) + ' tokens)'
                          if ctx_fill.get('enabled') else 'off'))
        if result.get('context_fill_notice'):
            lines.append(result['context_fill_notice'])
        hermes_p = result.get('hermes_platforms') or {}
        if hermes_p.get('attended') or hermes_p.get('unattended'):
            h_parts = []
            if hermes_p.get('attended'):
                h_parts.append('attended: ' + ', '.join(hermes_p['attended']))
            if hermes_p.get('unattended'):
                h_parts.append('unattended: ' + ', '.join(hermes_p['unattended']))
            lines.append('Hermes platform settings: ' + '; '.join(h_parts))
        if result.get('hermes_platforms_notice'):
            lines.append(result['hermes_platforms_notice'])
        if result.get('excluded_components'):
            lines.append('Excluded components: ' + ', '.join(result['excluded_components']))
        if result.get('exclusion_notice'):
            lines.append(result['exclusion_notice'])
        lines += [plain_text(notice) for notice in result.get('settings_notices') or []]
        lines += index_exclusion_lines(result.get('index_exclusions'))
        if result.get('index_exclusions_notice') and not (result.get('index_exclusions') or {}).get('error'):
            lines.append(result['index_exclusions_notice'])
        lines += env_override_lines(result.get('env_overrides'))
        lines.append('Local checks make no model calls. No background scheduler is installed.')
        return '\n'.join(lines)
    if command == 'recap':
        if isinstance(result.get('daily_summary'), dict):
            from vesper.recap import format_human
            return format_human(result)
        local = result.get('timezone') == 'local'
        lines = ['Source-linked activity: ' + (result['from'] or 'no start limit') + ' - ' + result['through'] +
                 (' (local day; ' if local else ' (UTC; ') + 'agent records, not independently verified facts)']
        if not result['items']:
            lines.append('No dated entries in this range.')
        for item in result['items']:
            lines.append('\n' + (item.get('day') or item['created_at'][:10]) + '  ' + plain_text(item['summary']))
            lines.append('Source: ' + plain_text(item['source']))
            for ref in item.get('refs', []):
                lines.append('  - ' + plain_text(ref))
            withheld = item.get('refs_withheld') or {}
            if withheld.get('private'):
                lines.append('  (' + str(withheld['private']) + ' private source link(s) withheld)')
            if withheld.get('missing'):
                lines.append('  (' + str(withheld['missing']) + ' source(s) no longer exist)')
        if result['truncated']:
            lines.append('Showing newest ' + str(result['shown']) + '/' + str(result['total']) +
                         ' entries; increase with --limit.')
        if result['undated_omitted']:
            lines.append(str(result['undated_omitted']) + ' undated or legacy-format entry/entries omitted.')
        if result.get('missing_source_omitted'):
            lines.append(str(result['missing_source_omitted']) + ' entry/entries omitted because their receipt file is missing.')
        if result.get('partial') or result.get('source_sync', {}).get('status') == 'degraded':
            lines.append('Warning: source sync is partial; use --json for details.')
        if any(w.get('kind') == 'receipt_view' for w in result.get('source_sync', {}).get('warnings', [])):
            lines.append('Warning: manual receipt view edit preserved; run vesper.py sync --recover-views to archive and regenerate.')
        return '\n'.join(lines)
    if command == 'journey':
        from vesper.journey import format_human
        return format_human(result)
    if command == 'parts':
        from vesper.parts import format_human
        return format_human(result)
    if command == 'companion-compact':
        if result.get('status') == 'off':
            return 'seed/companion is off or on hold. Nothing was moved.'
        lines = []
        for name, entry in result.get('files', {}).items():
            if entry.get('status') in ('compacted', 'planned'):
                action = 'will be moved to archive' if entry['status'] == 'planned' else 'moved to archive'
                lines.append(name + ': ' + str(entry.get('chars')) + ' -> ' + str(entry.get('chars_after')) + ' chars' +
                             (', ' + str(entry.get('moved_chars')) + ' chars ' + action + '.'))
                if entry.get('protected_cards'):
                    lines.append(name + ': ' + str(entry['protected_cards']) +
                                 ' card(s) belonging to active sessions are protected. Wait until they close to archive.')
                elif not entry.get('within_limit_after'):
                    lines.append(name + ' is still over the limit (' + str(entry.get('limit')) + ')' + rewrite_note(entry))
            elif entry.get('status') == 'needs_rewrite':
                lines.append(name + ': no dated older entries to move' + rewrite_note(entry))
            elif entry.get('status') == 'deferred_active_sessions':
                count = entry.get('protected_cards')
                detail = f' ({count} card(s))' if count else ''
                lines.append(name + ': nothing eligible to move; cards belong to active sessions' + detail + ' and will be archived once closed.')
            elif entry.get('status') == 'conflict':
                lines.append(name + ': file changed during compaction; nothing was moved, try again.')
            elif entry.get('status') == 'needs_attention':
                lines.append(name + ': ' + str(entry.get('reason', 'needs attention')) + '.')
            elif entry.get('status') in ('within_limit', 'limit_off'):
                lines.append(name + ': within limit, no changes.')
        if result.get('status') == 'needs_attention' and not result.get('files'):
            lines.append('Limits configuration could not be read; nothing was moved.' if result.get('limits_file') == 'invalid'
                         else 'Multiple companion folders found; nothing was moved.')
        return '\n'.join(lines + ['No text was deleted; no model was called.'])
    if command == 'state-compact':
        def vault_temp(count):
            return ', stale vault write copy/copies: ' + str(count) if isinstance(count, int) else ''

        if status == 'planned':
            return ('Old event logs: ' + str(result.get('events_prunable', 0)) + ' (approx. ' +
                    megabytes(result.get('event_bytes_prunable', 0)) + ' MB), stale temp files: ' +
                    str(result.get('stale_temp_files', 0)) + ', expired Jev cache: ' +
                    str(result.get('expired_jev_cache', 0)) + vault_temp(result.get('stale_vault_temp_files')) +
                    '. Nothing was changed.')
        lines = ['Removed old event logs: ' + str(result.get('events_removed', 0)) + ', stale temp files: ' +
                 str(result.get('temp_files_removed', 0)) + ', expired Jev cache: ' +
                 str(result.get('jev_cache_removed', 0)) + '.']
        if result.get('vacuum') == 'done':
            lines.append('Local index ' + megabytes(result.get('database_bytes_before', 0)) + ' MB -> ' +
                         megabytes(result.get('database_bytes_after', 0)) + ' MB.')
        elif result.get('vacuum') == 'busy':
            lines.append('Index is currently in use; VACUUM skipped. Retry once open sessions finish.')
        else:
            lines.append('VACUUM failed: ' + ascii_text(result.get('vacuum')))
        removed = result.get('vault_temp_files_removed')
        if isinstance(removed, int) and removed > 0:
            return '\n'.join(lines + ['Removed stale staging copy/copies in vault: ' + str(removed) +
                                       '. Notes were not modified.'])
        return '\n'.join(lines + ['Vault files were not modified.'])
    if command == 'feedback':
        if isinstance(result.get('notes'), list):
            return '\n'.join([f"Notes flagged wrong/stale more than ok: {len(result['notes'])}"] + [
                f"- {item.get('source')}: ok={item.get('ok', 0)}, wrong={item.get('wrong', 0)}, stale={item.get('stale', 0)}"
                for item in result['notes']])
        if result.get('success'):
            fb = result.get('feedback', {})
            return f"Feedback recorded ({result.get('target')} -> {result.get('verdict')}): ok={fb.get('ok', 0)}, wrong={fb.get('wrong', 0)}, stale={fb.get('stale', 0)}"
        return f"Could not record feedback: {result.get('message') or result.get('error', 'unknown error')}"
    if command == 'checkpoint':
        steps = result.get('steps') or {}
        parts = [f"{k}={v.get('status') if isinstance(v, dict) else v}" for k, v in steps.items()]
        summary = ', '.join(parts) if parts else 'no steps'
        lines = [f"Session checkpoint ({result.get('status', 'complete')}): {summary}."]
        if result.get('previous_card_archived') is True:
            lines.append('Previous handoff card for this session is archived.')
        if isinstance(result.get('evidence'), dict):
            evidence_status = result['evidence'].get('status', 'unknown')
            label = 'Write evidence: ' if evidence_status == 'verified' else 'Warning: Write evidence: '
            lines.append(label + plain_text(str(evidence_status)))
        goal = result.get('goal')
        if goal:
            lines.append('Session goal: ' + plain_text(goal['text']))
            if goal.get('other_named_sources'):
                lines.append('Notes not named in goal: ' + ', '.join(plain_text(path) for path in goal['other_named_sources']))
        touched = result.get('touched')
        if isinstance(touched, dict) and isinstance(touched.get('notes'), list):
            names = [plain_text(str(note.get('source'))) for note in touched['notes'] if isinstance(note, dict)]
            more = touched.get('more') or 0
            lines.append('Notes modified in this session (write log): ' + (', '.join(names) if names else 'none') +
                         (f' (+{more})' if more else ''))
        return '\n'.join(lines)

    if command == 'doctor':
        py_cmd = 'py -3' if sys.platform == 'win32' else 'python3'
        attention_count = doctor_attention_count(result)
        if not verbose:
            from vesper.formatters import format_doctor_card
            return format_doctor_card(
                result,
                installed_version=installed_version,
                vault_name=vault_name,
                attention_count=attention_count,
                issue_lines=_doctor_actionable_lines(result, py_cmd) if attention_count > 0 else (),
                use_color=use_color,
            )
        summary_line = (
            'All good; nothing needs your attention.'
            if attention_count == 0
            else f'{attention_count} item(s) need your attention.'
        )
        labels = {
            'never_seen': 'No real client session observed yet; tracking starts on your first conversation (Codex and Antigravity require trust approval first).',
            'observed_metadata': 'Session events are being observed normally.',
            'pending': 'Pending session events are waiting to be processed; sync with: ' + py_cmd + ' vesper.py sync',
            'needs_attention': 'An issue needs attention; details are listed below.',
        }
        lines = [
            summary_line,
            'Vesper ' + (installed_version or 'version unknown'),
            labels.get(status, 'Health check complete.'),
            'Pending work: ' + str(result.get('pending_events', 0)),
        ]
        lines += _doctor_actionable_lines(result, py_cmd)
        lines += lifecycle_lines(result)
        jev = result.get('jev') or {}
        if jev.get('kill_switch_source') == 'env' and jev.get('saved_mode', 'off') != 'off':
            lines.append('Jev advisor: disabled in this shell (saved mode: ' +
                         _doctor_jev_mode(jev.get('saved_mode'), jev.get('provider')) + ').')
        elif jev.get('mode', 'off') == 'off':
            lines.append('Jev advisor: off (no action needed).')
        else:
            lines.append('Jev advisor: ' + _doctor_jev_mode(jev['mode'], jev.get('provider')) +
                         (', provider: ' + plain_text(jev['provider']) + ' (' if jev.get('provider') not in (None, 'typesafe', 'vercel')
                          else ' (') + 'auto context: ' +
                         ('on' if jev.get('automatic_model_calls') else 'off') + '), last 24h ' +
                         str(jev.get('last_24h', {}).get('calls', 0)) + ' call(s)')
        ctx_fill = result.get('context_fill') or {}
        if ctx_fill.get('enabled'):
            lines.append('Context-fill reminder: on (first ' + str(ctx_fill.get('first_threshold', 150000)) +
                         ', repeat ' + str(ctx_fill.get('repeat_threshold', 75000)) + ' tokens)')
        elif ctx_fill.get('enabled') is False:
            lines.append('Context-fill reminder: off')
        lines += env_override_lines(result.get('env_overrides'))
        cov = result.get('receipt_coverage')
        if isinstance(cov, dict) and cov.get('total', 0) > 0:
            ratio = cov.get('ratio')
            pct = int(round(ratio * 100)) if ratio is not None else 0
            lines.append(f"Receipt coverage: {pct}% ({cov['covered']}/{cov['total']} session(s))")
        kf = result.get('knowledge_freshness')
        if isinstance(kf, dict) and kf.get('status') == 'unavailable':
            lines.append('Last knowledge distillation: unavailable (' + plain_text(kf.get('error') or 'error') + ').')
        elif isinstance(kf, dict):
            if kf.get('last_distilled_at') is not None:
                days = kf.get('days_ago', 0)
                when = 'today' if days == 0 else ('1 day ago' if days == 1 else f'{days} days ago')
                lines.append(f"Last knowledge distillation: {when} ({kf.get('receipts_since', 0)} receipt(s) since)")
            else:
                lines.append(f"Last knowledge distillation: none yet ({kf.get('receipts_since', 0)} receipt(s) total)")
        lines += index_exclusion_lines(result.get('index_exclusions') or {})
        backup = result.get('backup') or {}
        if backup.get('status') == 'remote_configured':
            lines.append('Backup (info): Git remote configured; a current restorable second copy is not verified.')
        elif backup:
            lines.append('Backup (info): No second copy of this vault could be verified. Keep a separate backup against disk failure.')
        if attention_count > 0:
            lines.append('Ask your agent to run "vesper doctor" for guided triage.')
        return '\n'.join(lines + update_lines(result.get('updates', {})))
    if status == 'recovery_required':
        return '\n'.join(update_lines(result))
    if result.get('verification') == 'metadata_only':
        return '\n'.join(update_lines(result) + ['Metadata check only; package installation was not attempted.'])
    if command == 'update' and status == 'plan':
        lines = [f"Update preview {result['current_version']} -> {result['version']}"]
        labels = {'added': 'Add', 'updated': 'Update', 'removed': 'Remove'}
        for name, action in result['files'].items():
            if action in labels:
                lines.append(labels[action] + ': ' + name)
        actions = {'register': 'register hooks', 'enable': 'enable hooks',
                   'clean_legacy': 'clean legacy entries', 'skip': 'skip', 'retire': 'retire registration'}
        for part, entry in result.get('hook_ownership', {}).items():
            if entry['state'] == 'on':
                continue
            for name, action in entry['files'].items():
                lines.append(f"{part} ({entry['state']}) {name} — {actions.get(action, action)}")
            for name, events in entry.get('registered', {}).items():
                lines.append(f"{part} ({entry['state']}) {name} — Vesper registration still active ({', '.join(events)})")
        if result.get('trust_review_files'):
            lines.append('Trust review required: ' + ', '.join(result['trust_review_files']))
        return '\n'.join(lines)
    if status == 'updated':
        message = 'Vesper updated: ' + str(result.get('from_version', installed_version or '?')) + ' -> ' + str(result['version'])
        if result.get('after_update_steps'):
            step_lines = ['Post-update steps:']
            for step in result['after_update_steps']:
                text = step.get('text') or step.get('summary', '')
                cmd = step.get('command')
                line = '  - ' + text
                if cmd:
                    line += f' ({cmd})'
                step_lines.append(line)
            message += '\n' + '\n'.join(step_lines)
        if result.get('removed'):
            message += '\nExcluded components removed: ' + ', '.join(result['removed']) + '.'
        if result.get('preserved_excluded'):
            message += '\nExcluded but modified files preserved: ' + ', '.join(result['preserved_excluded']) + '.'
        if result.get('orphaned_legacy_state'):
            message += ('\nFound ' + str(len(result['orphaned_legacy_state'])) + ' orphaned V2 flush record(s) '
                        '(status inflight, writer no longer running); not blocking, files untouched.')
        if result.get('stale_legacy_locks'):
            message += ('\nFound ' + str(len(result['stale_legacy_locks'])) + ' stale V2 lock folder(s) '
                        '(prompt_count.*.lock, older than 8 days); not blocking, files untouched.')
    elif status == 'available':
        message = 'New release available: ' + str(result.get('current_version', '?')) + ' -> ' + str(result['version']) + '\nTo update: python3 vesper.py update'
    elif status == 'noop':
        message = 'Vesper is up to date: ' + str(result.get('version', installed_version or '?'))
    elif status == 'dismissed':
        message = 'Update notice dismissed for version: ' + result['version']
    elif status in ('uninstalled', 'rolled_back'):
        message = ('Uninstall complete. User notes were preserved.' if status == 'uninstalled'
                   else 'Rolled back to previous version: ' + str(result.get('version', '?')))
        if result.get('kept_conflicts'):
            message += ('\nFiles left untouched because they changed after the interrupted operation: ' +
                        ', '.join(plain_text(name) for name in result['kept_conflicts']) +
                        '. Transaction journal saved in state: ' + plain_text(str(result.get('abandoned_journal', ''))))
    elif status == 'recovered':
        message = 'Interrupted operation recovered. Version: ' + str(result.get('version', '?'))
    elif command == 'context':
        records = result.get('records', [])
        message = '\n\n'.join(plain_text(r.get('source', '')) + '\n' + terminal_text(r.get('text', ''))
                                for r in records) or 'No matching sources found.'
        if result.get('hint'):
            message += '\n' + plain_text(result['hint'])
    elif command == 'project-scope':
        action = result.get('action', 'list')
        if action == 'list':
            if result.get('status') == 'absent':
                return 'Project scopes (.vesper-projects.json) not found.'
            if result.get('error'):
                return 'Project scopes (.vesper-projects.json) invalid: ' + plain_text(result['error'])
            lines = ['Project scopes (.vesper-projects.json):']
            folders = result.get('folders', {})
            missing = set(result.get('missing_folders', []))
            for f, p in sorted(folders.items()):
                extra = ' (missing from vault)' if f in missing else ''
                lines.append('  ' + plain_text(f) + ' -> ' + plain_text(p) + extra)
            for f in result.get('missing_folders', []):
                if f not in folders:
                    lines.append('  ' + plain_text(f) + ' (missing from vault)')
            for entry in result.get('invalid_entries', []) + result.get('duplicate_folders', []):
                lines.append('  ' + plain_text(entry) + ' (skipped)')
            shared = result.get('shared_unscoped')
            if shared and result.get('shared_unscoped_effective') is False:
                lines.append('  shared_unscoped: off (until skipped entries are fixed)')
            else:
                lines.append('  shared_unscoped: ' + ('on' if shared else 'off'))
            return '\n'.join(lines)
        elif action == 'add':
            return ('Folder added to project scope: ' + plain_text(result.get('folder', '')) + ' -> ' +
                    plain_text(result.get('project', '')) +
                    '\n  shared_unscoped: ' + ('on' if result.get('shared_unscoped') else 'off'))
        elif action == 'remove':
            return 'Folder removed from project scope: ' + plain_text(result.get('folder', ''))
        elif action == 'prune':
            pruned = result.get('pruned', [])
            if not pruned:
                return 'No missing folders to prune; all scoped folders exist in the vault.'
            invalid = result.get('pruned_invalid', [])
            if not invalid:
                return 'Removed ' + str(len(pruned)) + ' missing folder(s) from scope: ' + ', '.join(plain_text(f) for f in pruned)
            lines = ['Removed ' + str(len(pruned)) + ' entry/entries from scope:']
            lines += ['  ' + plain_text(entry) + ' (invalid)' for entry in invalid]
            lines += ['  ' + plain_text(f) + ' (missing from vault)' for f in result.get('pruned_missing', [])]
            return '\n'.join(lines)
    elif command == 'bridge':
        status = result.get('status')
        harness = result.get('harness', 'unknown')
        if status == 'installed' and harness == 'openbot':
            lines = ['OpenBot workspace bridge installed:']
            for path in result.get('backup_files') or []:
                lines.append('  Backup of previous AGENTS.md: ' + plain_text(path))
            for path in result.get('agent_files') or []:
                lines.append('  Agent instructions: ' + plain_text(path))
            for path in result.get('skill_files') or []:
                lines.append('  Skill: ' + plain_text(path))
            if result.get('project_roots'):
                lines.append('  Covered agent roots: ' + ', '.join(plain_text(r) for r in result['project_roots']))
            for warning in result.get('warnings') or []:
                lines.append('  Warning: ' + plain_text(warning))
            for cmd in result.get('recommended_commands') or []:
                lines.append('  Recommended provider bridge: ' + plain_text(cmd))
            return '\n'.join(lines)
        if status == 'installed':
            lines = ['Global bridge installed (' + harness + '):']
            if result.get('hook_file'):
                lines.append('  Hook config: ' + plain_text(result['hook_file']))
            if result.get('gemini_md'):
                lines.append('  Global instructions: ' + plain_text(result['gemini_md']))
            if result.get('gemini_md_manual_cleanup'):
                lines.append('  GEMINI.md requires manual cleanup: ' + plain_text(result['gemini_md_manual_cleanup']) +
                             ' (unmatched bridge marker or legacy vault line; file untouched)')
            if result.get('project_roots'):
                lines.append('  Covered project roots: ' + ', '.join(plain_text(r) for r in result['project_roots']))
            if result.get('replaced_owner'):
                lines.append('Replaced bridge owned by another vault (' + plain_text(result['replaced_owner']) + '); .bak backup created.')
            else:
                lines.append('Existing user settings preserved; .bak backup created.')
            return '\n'.join(lines)
        elif status == 'uninstalled':
            if harness == 'openbot':
                lines = ['OpenBot workspace bridge removed:']
                for path in result.get('backup_files') or []:
                    lines.append('  Backup of previous AGENTS.md: ' + plain_text(path))
                for path in result.get('agent_files') or []:
                    lines.append('  Cleaned instructions: ' + plain_text(path))
                for path in result.get('skill_files') or []:
                    lines.append('  Removed skill: ' + plain_text(path))
                lines.append('  Removed items: ' + str(result.get('removed_count', 0)))
                lines.append('User instruction and skill files were preserved.')
                return '\n'.join(lines)
            lines = ['Global bridge removed (' + harness + '):']
            if result.get('hook_file'):
                lines.append('  Hook config: ' + plain_text(result['hook_file']))
            lines.append('  Removed bridge entries: ' + str(result.get('removed_count', 0)))
            if result.get('gemini_md_manual_cleanup'):
                lines.append('  GEMINI.md requires manual cleanup: ' + plain_text(result['gemini_md_manual_cleanup']) +
                             ' (unmatched bridge marker or legacy vault line; file untouched)')
            lines.append('Other user settings were preserved.')
            return '\n'.join(lines)
    else:
        if command in ('sync', 'recover-views'):
            from vesper.formatters import format_sync_summary
            extra = []
            if result.get('recovered_views'):
                extra.append('Conflicting receipt views archived and regenerated: ' +
                             ', '.join(plain_text(item['source']) for item in result['recovered_views']))
            extra += (sync_copy_lines(result) if command == 'sync' else [])
            extra += (privacy_frontmatter_lines(result) if command == 'sync' else [])
            extra += supersedes_lines(result.get('supersedes_issues'), result.get('supersedes_issue_count'))
            if verbose:
                extra += index_exclusion_lines(result.get('index_exclusions'), pruned=True)
            elif (result.get('index_exclusions') or {}).get('status') == 'unavailable':
                extra += index_exclusion_lines(result.get('index_exclusions'), pruned=True)
            message = format_sync_summary(result, elapsed_ms=elapsed_ms, extra_lines=extra, use_color=use_color)
        else:
            message = 'Result: ' + str(status or 'complete')
    if command == 'skill-sync' and status == 'off' and result.get('note'):
        message += '\n' + plain_text(result['note'])
    if isinstance(result.get('evidence'), dict):
        evidence_status = result['evidence'].get('status', 'unknown')
        label = 'Write evidence: ' if evidence_status == 'verified' else 'Warning: Write evidence: '
        message += '\n' + label + plain_text(str(evidence_status))
    if command == 'receipt' and (result.get('learning') or {}).get('hint'):
        message += '\n' + plain_text(result['learning']['hint'])
    if result.get('trust_review_required'):
        message += '\n' + trust_review_line(result.get('trust_review_files'))
    if result.get('view_conflicts'):
        message += '\nReceipt views preserved: ' + ', '.join(plain_text(c['source']) for c in result['view_conflicts']) + '. Recover: vesper.py sync --recover-views'
    return message


TRUST_REVIEW = {
    '.codex/hooks.json': 'Codex: /hooks trust review',
    '.kiro/hooks/vesper.json': 'Kiro: Agent Hooks panel or CLI /hooks review',
    '.agents/hooks.json': 'Antigravity: trust the vault folder',
    '.claude/settings.local.json': 'Claude Code: no extra review required',
}


def trust_review_line(files):
    """Name only the clients whose hook definitions changed; an older updater gives no list."""
    changed = [name for name in TRUST_REVIEW if name in (files or ())]
    if not changed:
        return 'Hook definition changed: complete the trust review in your client and start a new session.'
    return ('Hook definition changed (' + ', '.join(changed) + '). ' +
            '; '.join(TRUST_REVIEW[name] for name in changed) + '. Then start a new session.')


_RECOVERY_REQUIRED_HINT = ('Incomplete update or rollback found; Vesper files may be between two versions. '
                           'To recover: vesper.py recover')


def with_recovery_hint(error):
    """An import failure while an update or rollback journal is pending names the recovery step.

    Files are replaced one at a time, so until recover finishes, a module of one release can import
    a name the other release's module lacks. The CLI adds this itself; here it covers the modules
    this entry imports and an older CLI. The state is the absolute one the installer pins."""
    if not isinstance(error, dict) or error.get('error') not in ('ImportError', 'ModuleNotFoundError') or error.get('hint'):
        return error
    try:
        config = read_runtime_pin(_vault_root())  # bounded, never blocks, BOM accepted
        raw_state = config.get('state') if isinstance(config, dict) else None
        state = Path(raw_state).expanduser() if isinstance(raw_state, str) and raw_state else None
        import os
        pending = state is not None and state.is_absolute() and os.path.lexists(state / 'update-journal.json')
    except (OSError, ValueError, RuntimeError):
        pending = False
    if not pending:
        return error
    return dict({'status': 'recovery_required', 'command': 'vesper.py recover'}, **error, hint=_RECOVERY_REQUIRED_HINT)


def print_error(error):
    """--json error on stderr with real characters as UTF-8 (#587), like the CLI's print_error.
    Kept here because a broken .vesper-runtime.json fails before the CLI module is loaded."""
    error = with_recovery_hint(error)
    if hasattr(sys.stderr, 'reconfigure'):
        try:
            sys.stderr.reconfigure(encoding='utf-8')
        except (OSError, ValueError):
            pass
    # Control characters (DEL, C1), bidi and other format controls, line separators and lone
    # surrogates stay escaped.
    text = ''.join(json.dumps(ch)[1:-1] if unicodedata.category(ch) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') else ch
                   for ch in json.dumps(error, ensure_ascii=False))
    try:
        print(text, file=sys.stderr)
    except UnicodeEncodeError:
        print(json.dumps(error, ensure_ascii=True), file=sys.stderr)


RUNTIME_PIN_BYTES = 64 * 1024  # the installer writes about a hundred bytes


_VAULT_ROOT = None


def _vault_root():
    if _VAULT_ROOT is not None:
        return _VAULT_ROOT
    here = Path(__file__).resolve()
    if here.parent.name == 'beyin' and len(here.parents) >= 4 and here.parents[1].name == 'scripts' and here.parents[2].name == '.claude':
        return here.parents[3]
    return here.parent


def read_runtime_pin(vault):
    """The parsed .vesper-runtime.json, read like every Vesper reader of it reads it.

    Only a regular file of at most RUNTIME_PIN_BYTES is read, and a pipe or device never blocks
    the reader. A UTF-8 BOM (Notepad, PowerShell 5) is accepted, as the installer accepts it.
    Raises OSError or ValueError (a JSONDecodeError for nesting past the decoder limit too).
    """
    import os
    import stat
    path = os.path.join(vault, '.vesper-runtime.json')
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError('.vesper-runtime.json normal bir dosya degil')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
    with open(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError('.vesper-runtime.json normal bir dosya degil')
        data = stream.read(RUNTIME_PIN_BYTES + 1)
    if len(data) > RUNTIME_PIN_BYTES:
        raise ValueError('.vesper-runtime.json beklenenden buyuk')
    try:
        return json.loads(data.decode('utf-8-sig'))
    except RecursionError:  # as vesper.core.load_json: nesting past the decoder's limit is malformed JSON
        raise json.JSONDecodeError('JSON nested too deeply', '', 0) from None


def _guard_scripts_folder(directory):
    """Put the vault's scripts folder first on sys.path, serving only Vesper's own modules."""
    folder = str(directory)
    path = Path(directory) / 'beyin' / 'import_guard.py'
    try:
        guard = sys.modules.get('beyin.import_guard')
        known = getattr(guard, '__file__', None)
        if not known or Path(known).resolve() != path.resolve():
            guard = type(sys)('beyin.import_guard')
            guard.__file__ = str(path)
            exec(compile(path.read_bytes(), guard.__file__, 'exec', dont_inherit=True), guard.__dict__)
        protected = guard.protect(folder) is True
    except Exception:
        protected = False
    if protected:
        sys.modules['beyin.import_guard'] = guard
        if sys.path[:1] != [folder]:
            sys.path.insert(0, folder)
    elif folder not in sys.path:
        sys.path.append(folder)


def _enable_state_pycache(raw_state, vault):
    """Put .pyc files in <state>/pycache so the vault never gets __pycache__."""
    if not isinstance(raw_state, str) or not raw_state:
        return
    try:
        state_path = Path(raw_state).expanduser().resolve()
        vault_path = Path(vault).resolve()
        if state_path == vault_path or vault_path in state_path.parents or state_path.is_symlink() or not state_path.is_dir():
            return
        cache_dir = state_path / 'pycache'
        if cache_dir.is_symlink():
            return
        cache_dir.mkdir(exist_ok=True)
        sys.pycache_prefix = str(cache_dir)
        sys.dont_write_bytecode = False
    except OSError:
        pass


def load_cli(directory):
    """Load the installed CLI module from the `vesper` package."""
    import vesper.cli as cli
    return cli


_GLOBAL_VALUE_FLAGS = frozenset(('--vault', '--state'))
_ALWAYS_JSON_COMMANDS = frozenset(('hook', 'note-read', 'note-edit', 'homepage-create', 'session-writes', 'session-undo', 'receipt-forget-preview',
                                   'receipt-forget', 'observation'))  # observation: the id, reading, quote and code stay together
_VALUE_TAKING_OPTIONS = frozenset((
    '--vault', '--state', '--project', '--client', '--limit', '--harness', '--event-id',
    '--summary', '--summary-file', '--ref', '--link', '--file', '--source', '--session',
    '--session-key', '--target', '--folder', '--name', '--kind', '--description', '--rules',
    '--audience', '--status', '--budget-chars', '--also', '--share', '--since', '--until',
    '--days', '--months', '--stale-days', '--digest-days', '--threshold', '--min-shared',
    '--scope', '--candidate', '--resolve', '--verdict', '--reason', '--confirm', '--text',
    '--provider', '--model', '--base-url', '--profile', '--note-language', '--context-mode',
    '--context-chars', '--index-exclude-dir', '--index-include-dir', '--index-exclude-root-dir',
    '--index-include-root-dir', '--action', '--workspace-id', '--record-id', '--event',
))


def _strip_mode_flags(argv):
    """Extract --json / --human / --print-config flags without touching values or args after `--`."""
    force_json = False
    has_human = False
    out = []
    i = 0
    after_double_dash = False
    while i < len(argv):
        arg = argv[i]
        if after_double_dash:
            out.append(arg)
            i += 1
            continue
        if arg == '--':
            after_double_dash = True
            out.append(arg)
            i += 1
            continue
        if arg in _VALUE_TAKING_OPTIONS and i + 1 < len(argv):
            out.extend((arg, argv[i + 1]))
            i += 2
            continue
        if arg == '--json':
            force_json = True
            i += 1
            continue
        if arg == '--human':
            has_human = True
            i += 1
            continue
        if arg == '--print-config':
            force_json = True
            out.append(arg)
            i += 1
            continue
        out.append(arg)
        i += 1
    return out, force_json, has_human


def _extract_leading_command_and_args(argv):
    """Find the subcommand after leading global flags and return (command, sub_argv, can_default_doctor)."""
    i = 0
    can_default = True
    while i < len(argv):
        arg = argv[i]
        if arg == '--':
            if i + 1 < len(argv):
                return argv[i + 1], argv[i + 2:], False
            return None, [], False
        if arg in _GLOBAL_VALUE_FLAGS:
            if i + 1 >= len(argv):
                return None, [], False
            nxt = argv[i + 1]
            if nxt in ('-h', '--help', '--') or nxt.startswith('--'):
                return None, [], False
            i += 2
            continue
        if any(arg.startswith(flag + '=') for flag in _GLOBAL_VALUE_FLAGS):
            i += 1
            continue
        if arg.startswith('-') and arg != '-':
            if arg not in ('--json', '--human'):
                can_default = False
            i += 1
            continue
        return arg, argv[i + 1:], False
    return None, [], can_default


def _scan_leading_argv(argv):
    """Scan leading global options before the subcommand (#955)."""
    cmd, _, can_default = _extract_leading_command_and_args(argv)
    return cmd, can_default


def _extract_command(argv):
    """Extract the subcommand after leading global options, defaulting to 'doctor'."""
    command, _ = _scan_leading_argv(argv)
    return command if command is not None else 'doctor'


def _replace_command_token(argv, old_cmd, new_cmd):
    """Replace only the subcommand token itself, never option values."""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == '--':
            if i + 1 < len(argv) and argv[i + 1] == old_cmd:
                return argv[:i + 1] + [new_cmd] + argv[i + 2:]
            return argv
        if arg in _GLOBAL_VALUE_FLAGS and i + 1 < len(argv):
            i += 2
            continue
        if any(arg.startswith(flag + '=') for flag in _GLOBAL_VALUE_FLAGS):
            i += 1
            continue
        if arg.startswith('-') and arg != '-':
            i += 1
            continue
        if arg == old_cmd:
            return argv[:i] + [new_cmd] + argv[i + 1:]
        return argv
    return argv


def _strip_verbose_flags(argv):
    """Remove --verbose / -v before `--` without touching option values."""
    verbose = False
    out = []
    i = 0
    after_double_dash = False
    while i < len(argv):
        arg = argv[i]
        if after_double_dash:
            out.append(arg)
            i += 1
            continue
        if arg == '--':
            after_double_dash = True
            out.append(arg)
            i += 1
            continue
        if arg in _VALUE_TAKING_OPTIONS and i + 1 < len(argv):
            out.extend((arg, argv[i + 1]))
            i += 2
            continue
        if arg in ('--verbose', '-v'):
            verbose = True
            i += 1
            continue
        out.append(arg)
        i += 1
    return out, verbose


def _print_version(as_json):
    """The installed version from .vesper-version, nothing else: no state, index or network (#1374)."""
    import re
    try:
        version = (_vault_root() / '.vesper-version').read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        version = ''
    # Only the stamp the installer and updater write and accept. A damaged one (BOM, extra
    # lines, control characters) is unknown, not echoed to a terminal or a legacy code page.
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):
        print(json.dumps({'error': 'VersionUnknown', 'message': 'Vesper surumu bilinmiyor: .vesper-version okunamadi veya gecersiz.'})
              if as_json else 'Vesper surumu bilinmiyor: .vesper-version okunamadi veya gecersiz.', file=sys.stderr)
        return 1
    print(json.dumps({'version': version}) if as_json else 'Vesper ' + version)
    return 0


def main(argv=None):
    import time as _time
    started = _time.perf_counter()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    argv, force_json, has_human = _strip_mode_flags(raw_argv)
    human = (has_human or sys.stdout.isatty()) and not force_json
    if argv == ['--version']:
        return _print_version(force_json)
    found_command, sub_argv, default_doctor = _extract_leading_command_and_args(argv)
    if found_command is None and '--version' in argv and '--' not in argv:
        return _print_version(force_json)
    if found_command in ('saglik', 'health'):
        argv = _replace_command_token(argv, found_command, 'doctor')
        found_command = 'doctor'
    verbose = False
    if found_command in (None, 'doctor', 'sync', 'recover-views'):
        argv, verbose = _strip_verbose_flags(argv)
        if verbose:
            found_command, sub_argv, default_doctor = _extract_leading_command_and_args(argv)
    command = found_command if found_command is not None else 'doctor'
    if command in _ALWAYS_JSON_COMMANDS:
        human = False  # These commands have a JSON contract, including on a terminal.
    if human:
        # A piped or redirected Windows console uses a legacy code page (cp1252 has no s-cedilla);
        # write redirected human output as UTF-8 so stored text and paths survive intact.
        # Keep the interactive terminal's encoding and replacement behavior.
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, 'reconfigure'):
                try:
                    if stream.isatty():
                        stream.reconfigure(errors='replace')
                    else:
                        stream.reconfigure(encoding='utf-8', errors='replace')
                except (OSError, ValueError):
                    pass
    vault = _vault_root()
    stamp = vault / '.vesper-version'
    installed_version = None
    try:
        try:  # shown only; a stamp that does not decode is unknown, as in --version
            installed_version = stamp.read_text(encoding='utf-8').strip() if stamp.is_file() else None
        except (OSError, UnicodeError):
            installed_version = None
        config_path = vault / '.vesper-runtime.json'
        if not config_path.is_file():
            raise ValueError('Kurulum ayari eksik; install.py ile bu vault kurulumunu tamamlayin.')
        try:
            config = read_runtime_pin(vault)
        except ValueError as exc:  # JSONDecodeError, UnicodeDecodeError or too large: name the file (#587)
            raise ValueError('Kurulum ayari okunamadi: .vesper-runtime.json gecerli JSON degil (' + str(exc) + ').') from None
        directory = vault / '.claude/scripts'
        _guard_scripts_folder(directory)
        cli = None
        raw_state = config.get('state') if isinstance(config, dict) else None
        if isinstance(raw_state, str) and raw_state and Path(raw_state).expanduser().is_absolute():
            _enable_state_pycache(raw_state, vault)
            cli = load_cli(directory)
            state = cli.resolve_state(vault, Path(raw_state))
            try:
                pinned_state = Path(raw_state).expanduser().resolve()
            except (OSError, ValueError, RuntimeError):
                pinned_state = None
            if state != pinned_state and command in ('receipt-forget-preview', 'receipt-forget'):
                print("Receipt preview uses this machine's default state directory.", file=sys.stderr)
            elif state != pinned_state:
                print('Warning: foreign default state path resolved to this machine\'s local state folder: ' +
                      plain_text(state) + '. Permanent fix: reinstall on this machine with install.py.', file=sys.stderr)
        else:
            # The installer always pins a resolved absolute path. A pin that is not absolute
            # here came from another OS through a synced vault (a Windows C:\ path on POSIX,
            # a /home path on Windows, #249) or was edited by hand. Read as a relative path it
            # would put the state under the working directory, so this machine's default
            # state is used instead; doctor reports the pin it could not use, and every command says
            # so on stderr (#205): stdout stays the command's own result, JSON included.
            cli = load_cli(directory)
            state = cli.default_state(vault)
            if command in ('receipt-forget-preview', 'receipt-forget'):
                print("Receipt preview uses this machine's default state directory.", file=sys.stderr)
            else:
                print('Warning: state path in .vesper-runtime.json (' + plain_text(raw_state) + ') is not absolute '
                      'on this machine; the vault may have been synced from another OS. Using this machine\'s '
                      'default state folder: ' + plain_text(state) + '. Permanent fix: reinstall on this machine '
                      'with install.py so hook commands point here too.', file=sys.stderr)
        if found_command in ('ara', 'search'):
            import vesper.search_cli as search_cli
            return search_cli.run_search(vault, state, sub_argv, force_json=force_json, prog='vesper.py ' + found_command)
        if found_command in ('link', 'unlink', 'status', 'gate', 'bagla', 'ayir', 'durum', 'kapi'):
            # Gate: link a project folder from inside it; its own small CLI, no index or sync engine.
            import vesper.gate as gate
            return gate.main([found_command] + sub_argv, vault=vault, state=state, as_json=force_json)
        if found_command in ('update', 'rollback', 'recover'):
            msg = 'The update, rollback, and recover commands are disabled in this standalone local build.'
            if force_json:
                print_error({'error': 'UnsupportedCommand', 'message': msg})
            else:
                print(msg, file=sys.stderr)
            return 2
        cli = cli or load_cli(directory)
        cli_args = (['--vault', str(vault), '--state', str(state)] +
                    (['--json'] if force_json else []) + argv + (['doctor'] if default_doctor else []))
        if command in ('recap', 'journey') and human:
            cli_args.append('--human')
        if not human:
            return cli.main(cli_args)
        from vesper.formatters import supports_color
        use_color = supports_color(sys.stdout)
        styled_output = (command == 'doctor' and not verbose) or command in ('sync', 'recover-views')
        if hasattr(cli, 'main') and 'return_result' in getattr(getattr(cli, 'main'), '__code__', {}).co_varnames:
            result, code = cli.main(cli_args, return_result=True)
            elapsed_ms = (_time.perf_counter() - started) * 1000.0
            try:
                message = human_result(
                    result,
                    command,
                    installed_version,
                    verbose=verbose,
                    vault_name=vault.name,
                    elapsed_ms=elapsed_ms,
                    use_color=use_color and not code,
                )
            except (ValueError, TypeError, AttributeError):
                # A result human_result cannot shape (history returns a list) prints as the JSON
                # the captured path below shows, not as a failed command.
                styled_output = False
                message = ('Islem tamamlanamadi; ayrinti icin ayni komutu --json ile calistir.' if code
                           else json.dumps(result, ensure_ascii=True, indent=2))
        else:
            from contextlib import redirect_stdout, redirect_stderr
            import io
            output, error = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                code = cli.main(cli_args)
            elapsed_ms = (_time.perf_counter() - started) * 1000.0
            value = output.getvalue() if not code else error.getvalue()
            try:
                result = json.loads(value)
                message = human_result(
                    result,
                    command,
                    installed_version,
                    verbose=verbose,
                    vault_name=vault.name,
                    elapsed_ms=elapsed_ms,
                    use_color=use_color and not code,
                )
            except (ValueError, TypeError, AttributeError):
                styled_output = False
                message = 'Islem tamamlanamadi; ayrinti icin ayni komutu --json ile calistir.' if code else value.strip()
        print_human(message, sys.stderr if code else sys.stdout, styled=styled_output and not code)
        return code
    except Exception as exc:
        error = {'error': type(exc).__name__, 'message': str(exc)}
        if command in ('receipt-forget-preview', 'receipt-forget'):
            error = {'error': 'PreviewError', 'message': 'Could not load local receipt preview configuration'}
        if human:
            print_human(human_result(error, command, installed_version), sys.stderr)
        else:
            print_error(error)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
