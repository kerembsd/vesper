"""Companion folder discovery, Markdown section parsing, and rule scope helpers (Layer 2)."""
import bisect
import io
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

NAMES = ('Core.md', 'Soul.md', 'Rules.md', 'Session.md', 'Threads.md', 'Journal.md')


LIMITS = {'Session.md': 3000, 'Threads.md': 8000}


LIMIT_RANGE = (1000, 200000)


DEFAULT_DIRECTORY = 'memory'


GLOBAL_RULE_SOFT_CAP = 8
GLOBAL_RULE_SESSION_CAP = 12


STARTERS = {
    'Core.md': (
        '# Core\n\n'
        'I am your thinking partner and second brain. We shape how we work together here.\n\n'
        '## Working Together\n'
        'Not yet personalized. Learn how the user prefers to be addressed, their focus areas, '
        'and expectations through conversation. Never invent unknown history.\n\n'
        '## How I Think & Decide\n'
        '- **Rejection criteria:** What makes you immediately dismiss an idea, approach, or recommendation.\n'
        '- **Taste & voice anchors:** Concrete examples of tone, style, or craft you want matched—not long ban lists.\n'
        '- **Known blind spots:** Recurring patterns you want pushed back on or sanity-checked.\n\n'
        '## Durable Preferences\n'
        'Record preferences the user states explicitly, along with their source.\n'
    ),
    'Rules.md': (
        '# Rules\n\n'
        'No corrections recorded yet. Apply the 2-strike gate: do not turn a one-off correction into a '
        'permanent rule unless the user explicitly asks for one or repeats it. Keep universal rules to '
        f'at most {GLOBAL_RULE_SOFT_CAP} concise items (1–2 dated lines each), preserving conditions, '
        'exceptions, and links to detail; prefer concrete positive examples over long ban lists. When '
        'at cap, merge duplicates or move project-specific rules to `projects/<project>/Rules.md`, '
        'leaving a single `[scope: <project>]` pointer here.\n'
    ),
    'Session.md': (
        '# Session\n\n'
        'No handoff recorded yet. At the end of meaningful work, write the outcome, rationale, '
        'open next step, and source links under `## YYYY-MM-DD HH:MM · <label> · <session_id[:8]>`. '
        'Take the timestamp from the hook context `now=` value, or the local system clock—never guess. '
        'In parallel sessions, edit only your own card.\n'
    ),
    'Threads.md': (
        '# Threads\n\n'
        '## Active Threads\n'
        'No active threads recorded yet.\n\n'
        '## Closed Threads\n'
    ),
    'Journal.md': (
        '# Journal\n\n'
        'Observations, lessons, and open questions from working together. '
        'Do not present inferences as established facts.\n'
    ),
}


def enabled(vault):
    """Keep an incomplete upgrade usable without guessing a configured vault's intent."""
    try:
        (Path(vault) / '.vesper-parts.json').lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        from vesper.parts import read_switches, stopped
        return 'seed/companion' not in stopped(read_switches(vault))
    except Exception:
        return False


def directory(vault, *, strict=False):
    """Reuse one existing local identity directory; never guess between identities.

    Strict discovery lets read-only diagnostics report inaccessible candidates instead
    of relying on pathlib predicates that suppress inspection errors on newer Python.
    Other callers retain their existing best-effort behavior.
    """
    if not enabled(vault):
        return None

    def is_type(path, kind):
        if not strict:
            return getattr(path, 'is_' + kind)()
        try:
            mode = path.stat(follow_symlinks=kind != 'symlink').st_mode
        except (FileNotFoundError, NotADirectoryError):
            return False
        return {'dir': stat.S_ISDIR, 'file': stat.S_ISREG, 'symlink': stat.S_ISLNK}[kind](mode)

    vault = Path(vault).resolve()
    candidates = []
    named = []
    inspection_errors = []
    for path in vault.iterdir():
        is_named = (path.name == DEFAULT_DIRECTORY or
                    path.name.casefold() in ('memory', 'companion'))
        try:
            if (path.name.startswith('.') or is_type(path, 'symlink') or not is_type(path, 'dir') or
                    re.search(r'(?i)(archive|arşiv|arsiv)', path.name)):
                continue
            if is_named:
                named.append(path)
            elif any(is_type(path / name, 'file') for name in ('Core.md', 'Soul.md')):
                candidates.append(path)
        except OSError as exc:
            # A named identity that cannot be inspected may still compete with
            # readable identities. Never silently select a different identity.
            # Ordinary-entry/Core/Soul failures retain their original exception.
            if strict and is_named:
                inspection_errors.append((path, exc))
                continue
            raise
    candidates = named or candidates
    if strict and inspection_errors:
        paths = ', '.join(str(path) for path, _ in inspection_errors)
        raise RuntimeError('cannot inspect companion directory candidates: ' + paths)
    if len(candidates) > 1:
        return None
    return candidates[0] if candidates else vault / DEFAULT_DIRECTORY


def check_limits(value):
    if not isinstance(value, dict) or set(value) - set(LIMITS) - {'schema'} or value.get('schema', 1) != 1:
        raise ValueError('companion limits accept only ' + ', '.join(LIMITS))
    for name in LIMITS:
        number = value.get(name, LIMITS[name])
        if type(number) is not int or not (number == 0 or LIMIT_RANGE[0] <= number <= LIMIT_RANGE[1]):
            raise ValueError(f'{name} limit must be 0 (off) or an integer between {LIMIT_RANGE[0]} and {LIMIT_RANGE[1]}')
    return {name: value.get(name, LIMITS[name]) for name in LIMITS}


def read_limits(state):
    """(limits, valid). Machine-local, beside the runtime state, never in .vesper-preferences.json:
    an older release rejects unknown preference fields, so a rollback would break its hooks.
    A damaged file falls back to the defaults here and is never silently rewritten."""
    path = Path(state) / 'companion-limits.json'
    if not path.exists() and not path.is_symlink():
        return dict(LIMITS), True
    try:
        if path.is_symlink():
            raise ValueError('symlink')
        return check_limits(json.loads(path.read_text(encoding='utf-8'))), True
    except (ValueError, OSError):
        return dict(LIMITS), False


FRONTMATTER = re.compile(r'---\s*\n[\s\S]*?---\s*\n?')  # the client's own pattern


MD_QUOTE = re.compile(r' {0,3}> ?')


MD_ITEM = re.compile(r'([-*+]|(\d{1,9})[.)])(?=[ \t]|$)([ \t]*)')


MD_BREAK = re.compile(r'[-_*=](?:[ \t]*[-_*=])*[ \t]*$')  # thematic breaks, setext underlines


MD_HEADING = re.compile(r'#{1,6}(?:[ \t]|$)')


MD_FENCE = re.compile(r'(`{3,}|~{3,})(.*)$')


MD_HTML = re.compile(r'<[A-Za-z/!?]')


MD_HTML_ENDS = ((re.compile(r'(?i)<(?:script|pre|style|textarea)(?:[\s>]|$)'),
                 re.compile(r'(?i)</(?:script|pre|style|textarea)>')),
                (re.compile(r'<!\[CDATA\['), re.compile(r'\]\]>')),
                (re.compile(r'<\?'), re.compile(r'\?>')),
                (re.compile(r'<![A-Za-z]'), re.compile(r'>')))


MD_DEFINITION = re.compile(r'\[[^\]\n]+\]:')


MD_TAGS = (re.compile(r'''<[A-Za-z/!](?:[^<>"']|"[^"]*"|'[^']*')*>'''), re.compile(r'<[A-Za-z/!?][^<>]*>'))


def _columns(text):
    """Leading indentation in columns, a tab reaching the next multiple of four."""
    width = 0
    for char in text:
        if char == ' ':
            width += 1
        elif char == '\t':
            width += 4 - width % 4
        else:
            break
    return width


def _markdown_text(text):
    """[(run, block)]: the Markdown paragraph and heading text of an instruction file, where
    the client looks for @imports. Runs are separated by blank lines; a block is one
    paragraph, heading or list item line with its continuation lines.

    A line-level subset of CommonMark: frontmatter, fenced and indented code, HTML blocks,
    block comments, link definitions and thematic breaks are left out. Where a construct is
    unclear (an indented line, an unclosed fence) the line is left out too."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if text.startswith('﻿'):
        text = text[1:]
    if text.startswith('---') and text.find('---', 3) >= 0 and (front := FRONTMATTER.match(text)):
        text = text[front.end():]
    blocks, block = [], []
    state = {'run': 0}

    def close():
        if block:
            blocks.append((state['run'], '\n'.join(block)))
            block.clear()

    fence = html = None
    comment = False
    prev, depth, stack = 'blank', 0, []
    for line in text.split('\n'):
        if comment:
            end = line.find('-->')
            if end >= 0:
                # The client strips the comment and still reads the rest of this line.
                comment = False
                blocks.append((state['run'], line[end + 3:]))
                prev = 'other'
            continue
        rest, level = line, 0
        while quote := MD_QUOTE.match(rest):
            rest, level = rest[quote.end():], level + 1
        width, inner = _columns(rest), rest.lstrip(' \t')
        if fence is not None:
            mark = MD_FENCE.match(inner)
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= fence[1] and not mark[2].strip() \
                    and fence[2] <= width <= fence[2] + 3:
                fence, prev = None, 'other'
            elif mark and width < fence[2]:
                fence = (mark[1][0], len(mark[1]), width)  # unclear nesting: stay in code
            continue
        if html is not None:
            if html == 'blank':
                if inner:
                    continue
                html = None
            else:
                if html.search(line):
                    html, prev = None, 'other'
                continue
        if not inner:
            close()
            state['run'] += 1
            prev = 'blank'
            continue
        if level != depth:
            # Another quote level is another container: no paragraph to continue.
            close()
            depth, stack, prev = level, [], 'blank'
        if prev != 'para':
            while stack and stack[-1] > width:
                stack.pop()
        if width >= (stack[-1] if stack else 0) + 4:
            if prev == 'para':
                block.append(line)  # a paragraph continues: indented code cannot interrupt it
            else:
                close()
                prev = 'code'
            continue
        item = MD_ITEM.match(inner)
        content = inner
        if MD_BREAK.match(inner):
            close()
            prev = 'other'
            continue
        if item:
            after = inner[item.end():]
            real = prev != 'para' or (after and (item[2] is None or int(item[2]) == 1))
            if not real:
                block.append(line)
                continue
            close()
            while stack and stack[-1] > width:
                stack.pop()
            spaces = _columns(item[3]) if after else 0
            marker = width + len(item[1])
            stack.append(marker + (spaces if 1 <= spaces <= 4 else 1))
            if not after:
                prev = 'empty'
                continue
            if spaces > 4:
                prev = 'code'  # an item that opens with indented code
                continue
            content = after
        if (mark := MD_FENCE.match(content)) and not (mark[1][0] == '`' and '`' in mark[2]):
            close()
            fence = (mark[1][0], len(mark[1]), stack[-1] if item else width)
            prev = 'other'
            continue
        if MD_HTML.match(content):
            close()
            prev = 'other'
            if content.startswith('<!--'):
                end = content.find('-->', 4)
                if end < 0:
                    comment = True
                else:
                    blocks.append((state['run'], content[end + 3:]))
                continue
            for start, finish in MD_HTML_ENDS:
                if begin := start.match(content):
                    if not finish.search(content, begin.end()):
                        html = finish
                    break
            else:
                html = 'blank'
            continue
        if not item and prev != 'para' and MD_DEFINITION.match(content):
            close()
            prev = 'other'
            continue
        if item or prev != 'para':
            close()
        block.append(line)
        if MD_HEADING.match(content):
            close()
            prev = 'other'
        else:
            prev = 'para'
    close()
    return blocks


def _between(block, opener, closer):
    """[(start, end)] of opener ... closer, left to right; an unclosed one runs to the end."""
    found, at = [], block.find(opener)
    while at >= 0:
        close = block.find(closer, at + len(opener))
        if opener == '<!--' and block.startswith(('>', '->'), at + 4):
            close = block.find('>', at + 4) - len(closer) + 1  # <!--> and <!---> are whole
        end = len(block) if close < 0 else close + len(closer)
        found.append((at, end))
        at = block.find(opener, end) if close >= 0 else -1
    return found


def _visible(block):
    """The block with every non-text inline span (code, HTML, comments, link targets,
    images) replaced by \\x00, newlines kept, and whether a construct was unclear: then
    everything from that point is hidden as well. Linear in the block, whatever it holds."""
    poison = len(block)
    spans, runs = [], list(re.finditer('`+', block))
    i = 0
    while i < len(runs):
        opener = runs[i]
        if opener.start() and block[opener.start() - 1] == '\\':
            poison = opener.start()  # an escaped backtick: pairing unclear
            break
        closer = next((j for j in range(i + 1, len(runs)) if len(runs[j][0]) == len(opener[0])), None)
        if closer is None:
            poison = opener.start()  # a lone backtick may pair outside this block
            break
        spans.append((opener.start(), runs[closer].end()))
        i = closer + 1
    highs = [high for _, high in spans]

    def overlapping(start, end):
        # Code spans are sorted and disjoint: those meeting [start, end).
        index = bisect.bisect_right(highs, start)
        while index < len(spans) and spans[index][0] < end:
            yield spans[index]
            index += 1

    comments = _between(block, '<!--', '-->')
    if comments and comments[-1][1] == len(block) and not block.endswith('-->'):
        poison = min(poison, comments[-1][0])  # an unclosed comment runs on
    regions = comments + _between(block, '<![CDATA[', ']]>') + _between(block, '<?', '?>')
    regions += [(match.start(), match.end()) for pattern in MD_TAGS for match in pattern.finditer(block)]
    for start, end in regions:
        for low, high in overlapping(start, end):
            # HTML inside a code span is code; any other overlap leaves precedence unclear.
            if not (low < start and end <= high):
                poison = min(poison, low, start)
    regions.extend(spans)
    # Link targets and titles, up to the next ")"; a quote left open there may hide a ")".
    closes = [match.start() for match in re.finditer(r'\)', block)]
    quotes = {quote: [0] for quote in '"\''}
    for char in block:
        for quote, counts in quotes.items():
            counts.append(counts[-1] + (char == quote))
    for match in re.finditer(r'\]\(', block):
        index = bisect.bisect_left(closes, match.end())
        end = closes[index] + 1 if index < len(closes) else len(block)
        regions.append((match.start(), end))
        if index == len(closes) or any((counts[end] - counts[match.end()]) % 2 for counts in quotes.values()):
            poison = min(poison, match.start())
    # Image text, up to its target (or its "]" without one).
    targets = [match.start() for match in re.finditer(r'\]\(', block)]
    brackets = [match.start() for match in re.finditer(r'\]', block)]
    for match in re.finditer(r'!\[', block):
        index = bisect.bisect_left(targets, match.end())
        if index == len(targets):
            index = bisect.bisect_left(brackets, match.end())
            end = brackets[index] + 1 if index < len(brackets) else len(block)
        else:
            end = targets[index] + 1
        regions.append((match.start(), end))
    delta = [0] * (len(block) + 1)
    for start, end in regions:  # a difference array: overlapping regions stay linear
        delta[start] += 1
        delta[min(end, len(block))] -= 1
    shown, depth = [], 0
    for index, char in enumerate(block):
        depth += delta[index]
        shown.append('\n' if char == '\n' else '\x00' if depth > 0 or index >= poison else char)
    return ''.join(shown), poison < len(block)


THREAD_CHECKPOINT_MARKER = re.compile(r"<!-- vesper-checkpoint-thread:([a-f0-9]{64}) -->(?:\r?\n)?\Z")


def companion_chars(name, text):
    """Count visible content and leave checkpoint retry metadata outside the Threads limit."""
    if name != 'Threads.md':
        return len(text)
    # Match the untranslated universal newlines used by size(), including bare CR.
    lines = (match[0] for match in re.finditer(r'[^\r\n]*(?:\r\n?|\n)|[^\r\n]+\Z', text))
    return sum(len(line) for line in lines if not THREAD_CHECKPOINT_MARKER.fullmatch(line))


FOLD = str.maketrans('ıİ', 'iI')


def fold(text):
    """Lowercase ASCII-ish form for matching: ı/İ become i, combining marks drop."""
    decomposed = unicodedata.normalize('NFKD', text.translate(FOLD))
    return ''.join(c for c in decomposed if not unicodedata.combining(c)).lower()


_LINE_START = r'(?:^|(?<=\A\ufeff))'


_ACTIVE_THREADS = re.compile(r'(?im)' + _LINE_START +
                             r'## (?:(?:Active|Open)(?:[ \t][^\n]*)?|Aktif[^\n]*|A[çc][ıi]k(?:[ \t][^\n]*)?)\s*$')


_CLOSED_THREADS = re.compile(r'(?im)' + _LINE_START + r'## (?:Closed|Kapan|Kapalı)')


def thread_section(text):
    """Offsets of the first active Threads.md heading and of the first closed heading after it.

    Either is None when absent; without an active heading, closed is the first closed heading.
    Headings inside fenced examples do not count. The opening shows text[active:closed] and
    `vesper.py checkpoint` writes a new thread there, so both read the same boundary (#1001)."""
    starts = headings(text, 2)
    active = next((i for i in starts if _ACTIVE_THREADS.match(text, i)), None)
    closed = next((i for i in starts if (active is None or i > active) and _CLOSED_THREADS.match(text, i)), None)
    return active, closed


RULE = re.compile(r'^(?:[-*+]|\d+[.)])[ \t]')


FENCE = re.compile(r'[ \t]{0,3}(`{3,}|~{3,})')


_SCOPE_NAME = r'[\w\-̀-ͯ]+(?:\.[\w\-̀-ͯ]+)*'


SCOPE_TAG = re.compile(r'(?i)(?:\[(?:scope|kapsam):([^\[\]]+)\]|\b(?:scope|kapsam):\s*('
                       + _SCOPE_NAME + r'(?:\s*,\s*' + _SCOPE_NAME + r')*))')


def scope_key(value):
    # Match Turkish uppercase and dotted/dotless i consistently with source names.
    return fold(str(value).strip())


def rule_scopes(rule_text):
    """Set of lower-cased scope names for a rule, or empty set for global."""
    scopes = set()
    for match in SCOPE_TAG.finditer(rule_text):
        raw = match.group(1) or match.group(2)
        if raw:
            for item in raw.split(','):
                cleaned = scope_key(item)
                if cleaned and cleaned not in ('global', 'genel', 'all', 'herkes'):
                    scopes.add(cleaned)
    return scopes


def count_rules(text):
    """Count top-level global vs. scoped rule items in Rules.md.

    Ignores YAML frontmatter and fenced code blocks. Multi-line rule items carry any
    [scope: ...] / [kapsam: ...] tag appearing on continuation lines; rules with a
    project scope are counted as scoped pointers and excluded from global_rules.
    """
    if not text:
        return {'global_rules': 0, 'scoped_rules': 0, 'total': 0}
    body = text.replace('\r\n', '\n').replace('\r', '\n').removeprefix('\ufeff')
    if body.startswith('---') and body.find('---', 3) >= 0:
        front = FRONTMATTER.match(body)
        if front:
            body = body[front.end():]
    global_count = 0
    scoped_count = 0
    fence = None
    in_rule = False
    current_scopes = set()

    def flush():
        nonlocal global_count, scoped_count, in_rule, current_scopes
        if in_rule:
            if current_scopes:
                scoped_count += 1
            else:
                global_count += 1
            in_rule = False
            current_scopes = set()

    for line in body.split('\n'):
        match = FENCE.match(line)
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not line[match.end():].strip():
                fence = None
            continue
        if match:
            fence = match[1]
            continue
        if RULE.match(line):
            flush()
            in_rule = True
            current_scopes = set(rule_scopes(line))
        elif in_rule:
            stripped = line.lstrip(' \t')
            if not stripped or MD_HEADING.match(stripped):
                flush()
            else:
                current_scopes.update(rule_scopes(line))
    flush()
    return {'global_rules': global_count, 'scoped_rules': scoped_count, 'total': global_count + scoped_count}


def headings(text, level, *, lf_only=False):
    """Real Markdown headings, excluding examples inside fenced code blocks.

    A BOM at the start of the file is not part of the first line: its heading offset
    points just after the BOM (#1412)."""
    found, fence, offset = [], None, 0
    # Excerpts use multiline anchors, so only LF starts a fence there.
    lines_in = io.StringIO(text) if lf_only else text.splitlines(keepends=True)
    for line in lines_in:
        if not offset and line.startswith('\ufeff'):
            line, offset = line[1:], 1
        match = FENCE.match(line)
        if fence:
            if (match and match[1][0] == fence[0] and len(match[1]) >= len(fence)
                    and not line[match.end():].strip()):
                fence = None
        elif match:
            fence = match[1]
        elif re.match(r'^#{' + str(level) + r'} [^\n]+', line):
            found.append(offset)
        offset += len(line)
    return found

