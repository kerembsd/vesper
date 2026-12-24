"""Frontmatter parsing/rendering and remote-sharing policy checks (Layer 2).

Depends only on util and core_text.
"""
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat

from vesper.util import MAX_RECORD_DEPTH, _has_conflict_markers, _is_link_or_reparse
from vesper.core_text import _check_record_depth, _marker, _scope_key, _scope_path, effective_visibility, normalize_privacy_metadata, normalize_trust_metadata

FRONTMATTER_TOO_DEEP = 'frontmatter nested too deeply (at most %d levels)' % MAX_RECORD_DEPTH


def _yaml_scalar(value):
    """Decode a bounded YAML string; plain list items are never coerced."""
    value = value.strip()
    if value.startswith('"'):
        result = json.loads(value)
        if isinstance(result, str):
            return result
    elif re.fullmatch(r"'(?:[^']|'')*'", value):
        return value[1:-1].replace("''", "'")
    elif (value and value[0] not in '|>&*!#[]{}"\'`@%'
          and not re.match(r'[-?:](?:\s|$)', value)
          and not re.search(r':(?:\s|$)|\s#', value)):
        return value
    raise ValueError('unsupported YAML metadata; use JSON frontmatter')


def _quoted_scalar(value):
    """A quoted scalar ends at its closing quote; only a comment may follow it."""
    match = re.match(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'', value)
    if not match or not re.fullmatch(r'\s+#.*', value[match.end():]):
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    return _yaml_scalar(match[0])


def _plain_scalar(value):
    """A plain scalar ends at an unquoted `#` that follows whitespace or opens the value."""
    scalar = re.split(r'(?:^|\s)#', value, maxsplit=1)[0].rstrip()
    if not scalar:
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    if scalar != value.rstrip():
        # A trailing comment must not change the type: `priority: 2 # high` stays a number.
        try:
            return _json_value(scalar)
        except json.JSONDecodeError:
            pass
    return scalar


_FLOW_ITEM = re.compile(r'''"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,]+''')


_SPACES = re.compile(r'\s*')


def _yaml_sequence(value):
    """An inline `[a, "b", 'c']` list, walked by index so a long list costs linear time."""
    if not value.endswith(']'):
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    text, items = value[1:-1].strip(), []
    pos, end = 0, len(text)
    while pos < end:
        match = _FLOW_ITEM.match(text, pos)
        if not match:
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        item = match[0].strip()
        if item[0] not in '"\'' and any(char in item for char in '[]{}'):
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        items.append(_yaml_scalar(item))
        pos = _SPACES.match(text, match.end()).end()
        if pos < end:
            if text[pos] != ',':
                raise ValueError('unsupported YAML metadata; use JSON frontmatter')
            pos = _SPACES.match(text, pos + 1).end()
            if pos == end:
                raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    return items


def _finite_float(text):
    value = float(text)
    return value if math.isfinite(value) else text


_FINITE_NUMBERS = {'parse_constant': str, 'parse_float': _finite_float}


_JSON_VALUE = json.JSONDecoder(**_FINITE_NUMBERS)


def _json_value(text):
    """JSON decoding where nesting too deep for the parser is an ordinary per-note ValueError."""
    try:
        return _JSON_VALUE.decode(text)
    except RecursionError:
        raise ValueError(FRONTMATTER_TOO_DEEP) from None


def _parse_yaml_value(value):
    if not value.strip():
        return None
    if value[0] in '|>&*!':
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    try:
        return _json_value(value)
    except json.JSONDecodeError:
        if value.startswith("'") and value.endswith("'"):
            return value[1:-1].replace("''", "'")
        elif value.startswith('['):
            return _yaml_sequence(value.rstrip())
        elif re.fullmatch(r'\{\{[^{}\n]*\}\}', value.rstrip()):
            # A Templater placeholder is literal text until Obsidian expands it.
            return value.rstrip()
        elif value[0] == '{':
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        elif value[0] in '"\'':
            return _quoted_scalar(value)
        else:
            return _plain_scalar(value)


GATE_KEYS = ('visibility', 'trust', 'trusted', 'remote_allowed')


COMMA_LIST_KEYS = ('tags', 'aliases')


def _mapping_value(sub_key, value):
    """One `key: value` line of a single-level nested mapping."""
    parsed = _parse_yaml_value(value)
    if isinstance(parsed, dict):
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    if _nested_gate(sub_key, parsed):
        raise ValueError(f'nested {sub_key} is not applied; move it to top-level frontmatter')
    return parsed


def _nested_gate(sub_key, value):
    return sub_key in GATE_KEYS or (sub_key in ('status', 'kind') and _marker(value) == 'untrusted')


def _json_nested_gate_key(metadata):
    """The first exact gate key below the top level of JSON frontmatter, or None (#179 for JSON)."""
    stack = [value for value in metadata.values() if isinstance(value, (dict, list))]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for sub_key, value in item.items():
                if _nested_gate(sub_key, value):
                    return sub_key
                if isinstance(value, (dict, list)):
                    stack.append(value)
        else:
            stack.extend(value for value in item if isinstance(value, (dict, list)))
    return None


def _parse_frontmatter(text):
    """Parse source text and normalize privacy frontmatter, returning (metadata, body, warnings, conflict)."""
    if _has_conflict_markers(text):
        raise ValueError('unresolved git conflict markers; resolve the merge before sync')
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].lstrip('\ufeff').strip() != '---':
        return {}, text, [], False
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        raise ValueError('unterminated frontmatter')
    header = ''.join(lines[1:end]).strip()
    body = ''.join(lines[end + 1:])
    if header.startswith('{'):
        top_pairs = None
        def _capture_pairs(pairs):
            nonlocal top_pairs
            top_pairs = pairs
            return dict(pairs)
        metadata = json.loads(header, object_pairs_hook=_capture_pairs, **_FINITE_NUMBERS)
        if not isinstance(metadata, dict):
            raise ValueError('frontmatter must be an object')
        nested = _json_nested_gate_key(metadata)
        if nested is not None:
            raise ValueError(f'nested {nested} is not applied; move it to top-level frontmatter')
        normalized, warnings, conflict = normalize_privacy_metadata(metadata, pairs=top_pairs)
        normalized, trust_warnings = normalize_trust_metadata(normalized, pairs=top_pairs)
        return normalized, body, warnings + trust_warnings, conflict
    metadata = {}
    header_lines = header.splitlines()
    index = 0
    while index < len(header_lines):
        line = header_lines[index]
        index += 1
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        # Python's Unicode-aware word class lets localized Obsidian property
        # names start with a letter while still rejecting digits/punctuation.
        match = re.fullmatch(r'([^\W\d][\w-]*):[ \t]*(.*)', line)
        if not match or match[1] in metadata:
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        key, value = match.groups()
        if not value.strip():
            # Obsidian writes empty properties as `key:` and lists as indented `- item` blocks.
            # Single-level nested mapping (e.g. Claude Code auto-memory `metadata:`) writes indented `key: val` lines.
            items, mapping = [], {}
            indent, mode = None, None
            while index < len(header_lines) and header_lines[index].startswith((' ', '\t')):
                cur = header_lines[index]
                if cur.startswith('\t'):
                    raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                if mode is None:
                    list_match = re.fullmatch(r'( +)-[ ]+(.+)', cur)
                    map_match = re.fullmatch(r'( +)([^\W\d][\w-]*):[ \t]*(.*)', cur)
                    if list_match:
                        mode = 'list'
                        indent = list_match[1]
                        items.append(_yaml_scalar(list_match[2]))
                    elif map_match:
                        mode = 'mapping'
                        indent = map_match[1]
                        mapping[map_match[2]] = _mapping_value(map_match[2], map_match[3])
                    else:
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                elif mode == 'list':
                    list_match = re.fullmatch(r'( +)-[ ]+(.+)', cur)
                    if not list_match or list_match[1] != indent:
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                    items.append(_yaml_scalar(list_match[2]))
                elif mode == 'mapping':
                    if not cur.startswith(indent) or cur.startswith(indent + ' ') or cur.startswith(indent + '\t'):
                        # Mismatched, deeper or tabbed indentation is rejected.
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                    map_match = re.fullmatch(r'([^\W\d][\w-]*):[ \t]*(.*)', cur[len(indent):])
                    if not map_match or map_match[1] in mapping:
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                    mapping[map_match[1]] = _mapping_value(*map_match.groups())
                index += 1
            if mode == 'list':
                metadata[key] = items
            elif mode == 'mapping':
                metadata[key] = mapping
            else:
                metadata[key] = None
            continue
        parsed = _parse_yaml_value(value)
        # Obsidian reads an unquoted `tags: a, b` or `aliases: a, b` as a list. Other keys keep
        # their text: `title: Merhaba, dunya` or `project: Acme, Inc` stay one string, and a
        # task update renders the parsed metadata back into the note.
        if key in COMMA_LIST_KEYS and isinstance(parsed, str) and value[:1] not in '"\'' and ',' in parsed:
            items = [part.strip() for part in parsed.split(',') if part.strip()]
            if len(items) > 1:
                parsed = items
        metadata[key] = parsed
    normalized, warnings, conflict = normalize_privacy_metadata(metadata)
    normalized, trust_warnings = normalize_trust_metadata(normalized)
    return normalized, body, warnings + trust_warnings, conflict


def parse(text):
    """Parse source text, rejecting an unresolved Git merge before ingest.

    Frontmatter sync would refuse as nested too deeply is a ValueError here too, so every reader
    that parses notes itself (audit, lint, recap, note read, ...) skips the same notes, whatever
    its own stack depth or Python version.
    """
    try:
        metadata, body, _, _ = _parse_frontmatter(text)
    except RecursionError:
        raise ValueError(FRONTMATTER_TOO_DEEP) from None
    _check_record_depth(metadata, 'frontmatter')
    return metadata, body


def render(metadata, body):
    return '---\n' + json.dumps(metadata, ensure_ascii=False, indent=2) + '\n---\n' + body


def remote_allowed(record):
    """Local-only is a data policy, not a lower ranking or permission to send a title."""
    return (effective_visibility(record) in ('public', 'internal') and record.get('remote_allowed', True) is True
            and record.get('sensitivity', 'internal') in ('public', 'internal', 'normal'))


REMOTE_POLICY_FILE = '.vesper-remote.json'


REMOTE_POLICY_KEYS = ('local_only_folders', 'local_only_files')


REMOTE_POLICY_MAX_BYTES = 64 * 1024


def _unique_keys(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError('duplicate key')
    return dict(pairs)


def _policy_bytes(path):
    """One handle, no link following, regular file only, bounded, unchanged while read."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if os.path.lexists(path):  # a dangling link where O_NOFOLLOW is unavailable
            raise ValueError('remote policy must be a regular vault-local file') from None
        return None
    except OSError as exc:  # permission, a link refused by O_NOFOLLOW, anything else: not absent
        raise ValueError('remote policy file could not be read') from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):  # a directory or FIFO is never read
            raise ValueError('remote policy must be a regular vault-local file')
        raw = b''
        while len(raw) <= REMOTE_POLICY_MAX_BYTES:
            chunk = os.read(fd, REMOTE_POLICY_MAX_BYTES + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
        after = os.fstat(fd)
    except OSError as exc:
        raise ValueError('remote policy file could not be read') from exc
    finally:
        os.close(fd)
    if len(raw) > REMOTE_POLICY_MAX_BYTES:
        raise ValueError('remote policy file is larger than 64 KB')
    try:
        # A link (where O_NOFOLLOW is unavailable) or a replaced file is not the file just read.
        unchanged = (os.path.samestat(os.lstat(path), before) and
                     (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns))
    except OSError:
        unchanged = False
    if not unchanged:
        raise ValueError('remote policy file changed while it was read')
    return raw


def read_remote_policy(vault_root):
    """Vault-root paths whose records never reach a remote advisor (#1206); None when absent.

    Entries follow the .vesper-projects.json path rules (vault-relative, NFC, case-insensitive,
    folder boundary). Unlike that file, one bad entry invalidates the whole policy: any
    ValueError here means no remote request at all, never a partly applied policy. Only a
    missing file is absent; an unreadable one is invalid.
    """
    raw = _policy_bytes(Path(vault_root) / REMOTE_POLICY_FILE)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
    except RecursionError as exc:
        raise ValueError('remote policy JSON is too deeply nested') from exc
    except ValueError as exc:
        raise ValueError('invalid remote policy file; expected JSON without duplicate keys') from exc
    if not isinstance(data, dict) or set(data) - set(REMOTE_POLICY_KEYS):
        raise ValueError('remote policy accepts only local_only_folders and local_only_files')
    policy = {}
    for key in REMOTE_POLICY_KEYS:
        entries = data.get(key, [])
        if not isinstance(entries, list):
            raise ValueError(key + ' must be a list')
        if any(isinstance(entry, str) and ('*' in entry or '?' in entry) for entry in entries):
            # A pattern read as a literal folder would match nothing and keep nothing local.
            raise ValueError(key + ' entries are literal paths; * and ? are not supported')
        paths = []
        try:
            for entry in entries:
                path = _scope_path(entry)
                path.encode('utf-8')  # JSON escapes can decode to lone surrogates.
                if '\x00' in path:
                    raise ValueError('NUL in path')
                paths.append(PurePosixPath(path).as_posix())
        except ValueError:
            raise ValueError(key + ' entries must be vault-relative paths') from None
        policy[key] = paths
    return policy


def _policy_key(value):
    """_scope_key plus Turkish i: casefold keeps ı and İ apart from i, so `kaldık` missed `KALDIK`.

    Folding them together can only match more paths, which keeps more notes local.
    """
    return _scope_key(value).replace('i\u0307', 'i').replace('ı', 'i')


def policy_local_only(vault_root):
    """The path half of remote_gate: a predicate for vault-relative paths the remote policy keeps local.

    None without a policy file. Raises ValueError for an unusable policy, as remote_gate does.
    A writer that copies text from one note into another asks this as well as remote_allowed(),
    so a file kept local by path never feeds a note that remote models may read.
    """
    policy = read_remote_policy(vault_root)
    if policy is None:
        return None
    return _path_rule(vault_root, policy['local_only_folders'], policy['local_only_files'])


def _path_rule(vault_root, folders, files=(), *, unresolved=True):
    """True for a source in one of the folders or files; `unresolved` for a path outside the vault."""
    folders = tuple(_policy_key(folder) + '/' for folder in folders)
    files = {_policy_key(name) for name in files}
    root = os.path.realpath(vault_root)

    def matches(path):
        key = _policy_key(path)
        return key in files or key.startswith(folders)

    def local_only(source):
        source = str(source)
        if matches(source):
            return True
        if not source:
            return False
        # A directory link inside the vault (Takma -> Yerel) must not route around the rule:
        # match the resolved vault-relative path too; unresolvable or outside the vault stays local.
        try:
            real = os.path.relpath(os.path.realpath(os.path.join(root, source)), root)
        except (OSError, ValueError):
            return unresolved
        if os.path.isabs(real) or real == os.pardir or real.startswith(os.pardir + os.sep):
            return unresolved
        return matches(real)
    return local_only

