"""Pure Markdown block splitting and Turkish question-particle surfaces.

Zero internal imports (Layer 0 leaf).
"""
import re

BLOCK_TARGET = 900


BLOCK_OVERLAP = 200


HEAD_TITLE_CHARS = 160  # characters kept of each heading title in a block's heading path


_STRICT_PARTICLE_SURFACES = frozenset((
    "da", "de", "ta", "te", "daha", "si", "ya", "dan", "den", "ki", "sey", "gibi", "yeni", "cok", "tamam",
    "hepsi", "hepsini", "yap", "et", "degil", "isler", "isleri",
    "hakkinda", "ilgili", "konusunda", "notlarda", "notlarimizda", "neler", "nelere", "biliyoruz", "okumaliyim",
    "neden", "niye", "nicin", "kac", "nerede", "nereden", "nereye",
    "miyim", "muyum", "misin", "musun", "miyiz", "muyuz", "misiniz", "musunuz",
    "miydi", "muydu", "midir", "mudur",
))


_HEADING = re.compile(r" {0,3}(#{1,6})(?=[ \t]|$)")


_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")


_SENTENCE = re.compile(r"[.!?…][\"')\]]*\s+")


def _heading(bare):
    """(level, title) of an ATX heading line, or None. Linear in the line length."""
    match = _HEADING.match(bare)
    if not match:
        return None
    title = bare[match.end():].strip(" \t")
    body = title.rstrip("#")
    if body != title and body[-1:] in (" ", "\t"):  # a closing sequence needs a space before it
        title = body.rstrip(" \t")
    return len(match.group(1)), title.strip()


_BULLET_LINE = re.compile(r"\n(?=[-*+]\s)")


def _windows(text, start, end, target, overlap):
    """Cut an oversized span on bullet-list, sentence, then whitespace boundaries; windows overlap."""
    if end - start <= target + overlap:
        return [(start, end)]
    out = []
    cursor = start
    while cursor < end:
        limit = min(end, cursor + target + overlap)
        if limit >= end:
            out.append((cursor, end))
            break
        window = text[cursor:limit]
        cut = None
        for match in _BULLET_LINE.finditer(window, target // 2):
            cut = cursor + match.end()
        if cut is None:
            for match in _SENTENCE.finditer(window, target // 2):
                cut = cursor + match.end()
        if cut is None:
            space = max(window.rfind(" ", target // 2), window.rfind("\n", target // 2))
            cut = cursor + space + 1 if space > 0 else limit
        out.append((cursor, cut))
        # Carry the trailing bullet/sentences (or words) that fit in `overlap` into the next window.
        back = text[max(cursor + 1, cut - overlap):cut]
        bmatch = _BULLET_LINE.search(back)
        if bmatch and bmatch.end() < len(back):
            nxt = cut - len(back) + bmatch.end()
        else:
            match = _SENTENCE.search(back)
            if match and match.end() < len(back):
                nxt = cut - len(back) + match.end()
            else:
                space = back.find(" ")
                nxt = cut - len(back) + space + 1 if 0 <= space < len(back) - 1 else cut - len(back)
        cursor = max(nxt, cursor + 1)
    return out


def split_blocks(text, target=BLOCK_TARGET, overlap=BLOCK_OVERLAP):
    """Heading-aware Markdown blocks as (heading path, start, end) spans of `text`.

    Spans index the text itself, so a delivered excerpt is a verbatim slice. Blank lines
    separate paragraphs; ATX headings outside fenced code start a section and travel as a
    path of the two nearest headings. "#tag" lines and "# comments" inside code fences are
    not headings. CRLF text keeps its offsets.
    """
    units = []
    heads = []
    fence = None
    start = last = None
    offset = 0

    def close():
        nonlocal start, last
        if start is not None and last is not None and text[start:last].strip():
            units.append((" > ".join(title for _, title in heads[-2:]), start, last))
        start = last = None

    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        line_start, offset = offset, offset + len(line)
        marker = _FENCE.match(bare)
        if fence is not None:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = None
            last = line_start + len(bare)
            continue
        if marker:
            fence = marker.group(1)
            start = line_start if start is None else start
            last = line_start + len(bare)
            continue
        heading = _heading(bare)
        if heading:
            close()
            level = heading[0]
            while heads and heads[-1][0] >= level:
                heads.pop()
            heads.append((level, heading[1][:HEAD_TITLE_CHARS].rstrip()))
            continue
        if not bare.strip():
            close()
            continue
        start = line_start if start is None else start
        last = line_start + len(bare)
    close()
    spans = []
    for head, begin, end in units:
        for low, high in _windows(text, begin, end, target, overlap):
            piece = text[low:high]
            stripped = piece.strip()
            if stripped:
                low += len(piece) - len(piece.lstrip())
                spans.append((head, low, low + len(stripped)))
    return spans


def _partial(record, passages):
    """Whether the passages leave part of the record's text out."""
    covered, text = 0, record["text"]
    for _record, _head, start, end, _tokens_ in sorted(passages, key=lambda p: p[2]):
        if text[covered:start].strip():
            return True
        covered = max(covered, end)
    return bool(text[covered:].strip())

