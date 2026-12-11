"""A small, safe Markdown renderer for the text viewer.

Supports what most notes use: headings, paragraphs, lists (bulleted and numbered, one level
of nesting by indent), block quotes, fenced and indented code, horizontal rules, emphasis,
strong, inline code and links. Raw HTML is never passed through: every character of the
source is escaped first, and markup is only ever built from the escaped text. Links are
kept only for http, https and mailto; anything else stays plain text.
"""
from __future__ import annotations

import html
import re

_SAFE_URL = re.compile(r"^(https?://|mailto:)[^\s\"'<>`]+$", re.I)
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBER = re.compile(r"^(\s*)\d{1,9}[.)]\s+(.*)$")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def _inline(text: str) -> str:
    """Inline markup on one escaped run of text. Code spans are cut out first so nothing
    inside them is touched."""
    parts = re.split(r"(`+[^`]*?`+)", text)
    out = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) >= 2:
            inner = part.strip("`")
            out.append(f"<code>{html.escape(inner, quote=False)}</code>")
            continue
        out.append(_spans(part))
    return "".join(out)


def _link(match: re.Match) -> str:
    label, url = match.group(1), html.unescape(match.group(2)).strip()
    if not _SAFE_URL.match(url):
        return match.group(0)
    return (f'<a href="{html.escape(url, quote=True)}" rel="noopener noreferrer nofollow" target="_blank">'
            f"{label}</a>")


def _autolink(match: re.Match) -> str:
    url = html.unescape(match.group(1))
    if not _SAFE_URL.match(url):
        return match.group(0)
    shown = html.escape(url, quote=False)
    return f'<a href="{html.escape(url, quote=True)}" rel="noopener noreferrer nofollow" target="_blank">{shown}</a>'


def _spans(raw: str) -> str:
    text = html.escape(raw.replace("\x00", ""), quote=False)
    kept: list[str] = []

    def hold(markup: str) -> str:
        """Set finished links aside, so emphasis never reaches into an address."""
        kept.append(markup)
        return f"\x00{len(kept) - 1}\x00"

    def link(match: re.Match) -> str:
        made = _link(match)
        return hold(made) if made != match.group(0) else made

    def autolink(match: re.Match) -> str:
        made = _autolink(match)
        return hold(made) if made != match.group(0) else made

    text = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", link, text)
    text = re.sub(r"&lt;((?:https?://|mailto:)[^\s&]+)&gt;", autolink, text)
    text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"<strong>\2</strong>", text)
    text = re.sub(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", text)
    text = re.sub(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])", r"<em>\1</em>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], text)


def render(source: str) -> str:
    """Markdown source to an HTML fragment. Safe to put in a page: see the module note."""
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    para: list[str] = []
    lists: list[tuple[str, int]] = []   # (tag, indent) of open lists
    i = 0

    def flush_para() -> None:
        if para:
            out.append("<p>" + "<br>".join(_inline(line) for line in para) + "</p>")
            para.clear()

    def close_lists(to_indent: int = -1) -> None:
        while lists and lists[-1][1] > to_indent:
            out.append(f"</li></{lists.pop()[0]}>")

    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line):
            flush_para()
            close_lists()
            fence = _FENCE.match(line).group(1)
            body = []
            i += 1
            while i < len(lines) and not lines[i].lstrip().startswith(fence):
                body.append(lines[i])
                i += 1
            out.append("<pre><code>" + html.escape("\n".join(body), quote=False) + "</code></pre>")
            i += 1
            continue
        if not line.strip():
            flush_para()
            if not (lists and i + 1 < len(lines) and (_BULLET.match(lines[i + 1]) or _NUMBER.match(lines[i + 1]))):
                close_lists()
            i += 1
            continue
        if line.startswith(("    ", "\t")) and not lists and not para:
            body = []
            while i < len(lines) and (lines[i].startswith(("    ", "\t")) or not lines[i].strip()):
                body.append(lines[i][4:] if lines[i].startswith("    ") else lines[i][1:])
                i += 1
            out.append("<pre><code>" + html.escape("\n".join(body).rstrip("\n"), quote=False) + "</code></pre>")
            continue
        heading = _HEADING.match(line)
        if heading:
            flush_para()
            close_lists()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            i += 1
            continue
        if _RULE.match(line):
            flush_para()
            close_lists()
            out.append("<hr>")
            i += 1
            continue
        if line.lstrip().startswith(">"):
            flush_para()
            close_lists()
            quoted = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                quoted.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            out.append("<blockquote>" + render("\n".join(quoted)) + "</blockquote>")
            continue
        item = _BULLET.match(line) or _NUMBER.match(line)
        if item:
            flush_para()
            tag = "ul" if _BULLET.match(line) else "ol"
            indent = len(item.group(1).replace("\t", "    "))
            if lists and indent > lists[-1][1]:
                out.append(f"<{tag}><li>")
                lists.append((tag, indent))
            else:
                close_lists(indent)
                if lists and lists[-1][0] == tag:
                    out.append("</li><li>")
                else:
                    close_lists(indent - 1)
                    out.append(f"<{tag}><li>")
                    lists.append((tag, indent))
            out.append(_inline(item.group(2)))
            i += 1
            continue
        if lists:
            out.append(" " + _inline(line.strip()))   # a list item's continuation line
            i += 1
            continue
        para.append(line.strip())
        i += 1
    flush_para()
    close_lists()
    return "\n".join(out)
