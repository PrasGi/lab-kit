# plugins/lab/scripts/lablib/miniyaml.py
"""A small YAML subset parser, so hooks need nothing beyond the stdlib.

Supports: nested mappings by indentation, `- item` lists of scalars or of
mappings, inline lists `[a, b]`, quoted strings, ints, floats, booleans, null,
`#` comments and `|` block scalars. Anything else raises ValueError, so a config
the parser cannot read fails loudly instead of being half-read.
"""
from __future__ import annotations

import re
from typing import Any, List, Tuple

_INT = re.compile(r"^-?\d+$")
_FLOAT = re.compile(r"^-?\d+\.\d*$")


def _strip_comment(line: str) -> str:
    out = []
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"') and (i == 0 or line[i - 1] in " \t:[,-"):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def scalar(text: str) -> Any:
    t = text.strip()
    if t == "" or t in ("~", "null", "Null", "NULL"):
        return None
    if (t[0] == t[-1]) and t[0] in ("'", '"') and len(t) >= 2:
        return t[1:-1].replace("''", "'") if t[0] == "'" else t[1:-1]
    if t.startswith("[") and t.endswith("]"):
        inner = t[1:-1].strip()
        if not inner:
            return []
        return [scalar(p) for p in _split_inline(inner)]
    if t in ("true", "True", "yes"):
        return True
    if t in ("false", "False", "no"):
        return False
    if _INT.match(t):
        return int(t)
    if _FLOAT.match(t):
        return float(t)
    return t


def _split_inline(s: str) -> List[str]:
    parts, cur, quote = [], [], None
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            cur.append(ch)
        elif ch == ",":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts]


def loads(text: str) -> Any:
    raw = text.splitlines()
    lines: List[Tuple[int, str, int]] = []  # (indent, content, raw index)
    for idx, line in enumerate(raw):
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise ValueError("tabs are not allowed for indentation (line %d)" % (idx + 1))
        content = _strip_comment(line)
        if content.strip() == "":
            continue
        lines.append((len(content) - len(content.lstrip(" ")), content.strip(), idx))
    if not lines:
        return {}
    value, pos = _parse_block(lines, 0, lines[0][0], raw)
    if pos != len(lines):
        raise ValueError("unexpected indentation at line %d" % (lines[pos][2] + 1))
    return value


def _parse_block(lines, pos, indent, raw):
    if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
        return _parse_list(lines, pos, indent, raw)
    return _parse_map(lines, pos, indent, raw)


def _parse_list(lines, pos, indent, raw):
    out = []
    while pos < len(lines) and lines[pos][0] == indent and (
        lines[pos][1].startswith("- ") or lines[pos][1] == "-"
    ):
        raw_item = lines[pos][1][1:]
        item = raw_item.strip()
        if item == "":
            pos += 1
            if pos < len(lines) and lines[pos][0] > indent:
                val, pos = _parse_block(lines, pos, lines[pos][0], raw)
            else:
                val = None
            out.append(val)
            continue
        if re.match(r"^[^'\"\[][^:]*:(\s|$)", item):
            # list of mappings: "- key: value" then more keys indented further
            sub_indent = indent + 1 + (len(raw_item) - len(raw_item.lstrip(" ")))
            fake = [(sub_indent, item, lines[pos][2])]
            pos += 1
            while pos < len(lines) and lines[pos][0] > indent:
                fake.append(lines[pos])
                pos += 1
            val, used = _parse_map(fake, 0, sub_indent, raw)
            if used != len(fake):
                raise ValueError("bad list item near line %d" % (fake[used][2] + 1))
            out.append(val)
            continue
        out.append(scalar(item))
        pos += 1
    return out, pos


def _parse_map(lines, pos, indent, raw):
    out = {}
    while pos < len(lines) and lines[pos][0] == indent:
        content = lines[pos][1]
        m = re.match(r"^(\"[^\"]*\"|'[^']*'|[^:]+?):(\s+(.*))?$", content)
        if not m:
            raise ValueError("expected 'key: value' at line %d" % (lines[pos][2] + 1))
        key = scalar(m.group(1))
        rest = (m.group(3) or "").strip()
        pos += 1
        if rest in ("|", "|-", ">", ">-"):
            block = []
            start_raw = lines[pos - 1][2] + 1
            end_raw = lines[pos][2] if pos < len(lines) and lines[pos][0] <= indent else None
            # consume deeper lines
            while pos < len(lines) and lines[pos][0] > indent:
                pos += 1
            stop = lines[pos][2] if pos < len(lines) else len(raw)
            seg = raw[start_raw:stop]
            nonblank = [l for l in seg if l.strip()]
            pad = min((len(l) - len(l.lstrip(" ")) for l in nonblank), default=0)
            block = [l[pad:] for l in seg]
            while block and not block[-1].strip():
                block.pop()
            sep = "\n" if rest.startswith("|") else " "
            out[key] = sep.join(block) + ("" if rest.endswith("-") else "\n")
            del end_raw
            continue
        if rest == "":
            if pos < len(lines) and lines[pos][0] > indent:
                val, pos = _parse_block(lines, pos, lines[pos][0], raw)
            elif pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("- "):
                val, pos = _parse_list(lines, pos, indent, raw)
            else:
                val = None
            out[key] = val
        else:
            out[key] = scalar(rest)
    return out, pos
