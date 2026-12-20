# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import ast
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from actions.utils import COMMON_EXCLUDED_DIRS
from actions.utils.common_utils import (
    ATX_HEADING,
    SETEXT_UNDERLINE,
    THEMATIC_BREAK,
    close_code_span,
    markdown_block_lines,
)

URLS = {"https", "http", "ftp"}
SECTIONS = (
    "Args",
    "Attributes",
    "Methods",
    "Returns",
    "Yields",
    "Raises",
    "Example",
    "Examples",
    "Notes",
    "References",
)
SECTION_ALIASES = {
    "Arguments": "Args",
    "Usage": "Examples",
    "Usage Example": "Examples",
    "Usage Examples": "Examples",
    "Example Usage": "Examples",
    "Example": "Examples",
    "Return": "Returns",
    "Note": "Notes",
    "Reference": "References",
}
LIST_RX = re.compile(
    r"""^(\s*)(?:[-*+•]\s+|(?:\d+|[A-Za-z]|x{1,3}(?:ix|iv|v?i{0,3})|ix|iv|vi{1,3}|i{2,3}|X{1,3}(?:IX|IV|V?I{0,3})|IX|IV|VI{1,3}|I{2,3})[\.\)]\s+)"""
)
TABLE_RX = re.compile(r"^\s*\|.*\|\s*$")
TABLE_RULE_RX = re.compile(r"^\s*[:\-\|\s]{3,}$")
RST_SIMPLE_TABLE_RX = re.compile(r"^\s*={2,}(?:[ \t]+={2,})+\s*$")
RST_GRID_TABLE_RX = re.compile(r"^\s*\+(?:[-=]+\+)+\s*$")
TREE_CHARS = ("└", "├", "│", "─")

# Antipatterns for non-Google docstring styles
RST_FIELD_RX = re.compile(
    r"^\s*:(?:param(?:eter)?|arg(?:ument)?|key(?:word)?|type|raises?|except(?:ion)?|[ic]?var|vartype|returns?|rtype|yields?|ytype)(?::(?!`)|\s+[^\n]*:)",
    re.MULTILINE,
)
EPYDOC_RX = re.compile(r"^\s*@(?:param|type|return|rtype|raise)\b", re.MULTILINE)
NUMPY_UNDERLINE_SECTION_RX = re.compile(
    r"^\s*(?:Parameters|Returns|Yields|Receives|Other Parameters|Raises|Warns|Warnings|See Also|Notes|References|Examples|Attributes|Methods)[ \t]*\n[ \t]*-{3,}\s*$",
    re.MULTILINE,
)
TYPED_PARAM_RX = re.compile(  # "name (type):" starts a param at any indent; type tokens joined only by | or ,
    r"""\*{0,2}[A-Za-z_]\w*\s*\(\s*[\w.\[\]'"*-]+(?:\s*[|,]\s*[\w.\[\]'"*-]+)*\s*\)\s*:"""
)
GOOGLE_SECTION_RX = re.compile(
    r"^\s*(Args|Attributes|Methods|Returns|Yields|Raises|Example|Examples|Notes|References):\s*$", re.MULTILINE
)
NON_GOOGLE = {"numpy", "rest", "epydoc"}


def wrap_words(words: list[str], width: int, indent: int, min_words_per_line: int = 1) -> list[str]:
    """Wrap words to width with indent; optionally avoid very short orphan lines."""
    pad = " " * indent
    if not words:
        return []
    lines: list[list[str]] = []
    cur: list[str] = []
    cur_len = indent
    for w in words:
        need = len(w) + (1 if cur else 0)
        if cur and cur_len + need > width:
            lines.append(cur)
            cur, cur_len = [w], indent + len(w)
        else:
            cur.append(w)
            cur_len += need
    if cur:
        lines.append(cur)
    if min_words_per_line > 1:
        i = 1
        while i < len(lines):
            if len(lines[i]) < min_words_per_line and len(lines[i - 1]) > 1:
                donor = lines[i - 1][-1]
                this_len = len(pad) + sum(len(x) for x in lines[i]) + (len(lines[i]) - 1)
                if this_len + (1 if lines[i] else 0) + len(donor) <= width:
                    lines[i - 1].pop()
                    lines[i].insert(0, donor)
                    if i > 1 and len(lines[i - 1]) == 1:
                        i -= 1
                        continue
            i += 1
    return [pad + " ".join(line) for line in lines]


def _split_words(text: str) -> list[str]:
    """Split text on whitespace outside CommonMark inline code spans, preserving literal whitespace inside them."""
    if "`" not in text:
        return text.split()
    words, n, i, start = [], len(text), 0, -1
    while i < n:
        if text[i].isspace():
            if start != -1:
                words.append(text[start:i])
                start = -1
            i += 1
            continue
        if start == -1:
            start = i
        if text[i] == "\\" and i + 1 < n and text[i + 1] in ("\\", "`"):
            i += 2  # keep escaped backslashes/backticks from falsely toggling inline code spans
            continue
        if text[i] == "`":
            i, _ = close_code_span(text, i, n)
            continue
        i += 1
    if start != -1:
        words.append(text[start:])
    return words


def wrap_hanging(head: str, desc: str, width: int, cont_indent: int) -> list[str]:
    """Wrap 'head + desc' with hanging indent; ensure first continuation has ≥2 words."""
    room = width - len(head)
    words = _split_words(desc)
    if not words:
        return [head.rstrip()]
    take, used = [], 0
    for w in words:
        need = len(w) + (1 if take else 0)
        if used + need <= room:
            take.append(w)
            used += need
        else:
            break
    out: list[str] = []
    if take:
        out.append(head + " ".join(take))
        rest = words[len(take) :]
    else:
        out.append(head.rstrip())
        rest = words
    out.extend(wrap_words(rest, width, cont_indent, min_words_per_line=2))
    return out


def is_list_item(s: str) -> bool:
    """Return True if s looks like a bullet/numbered list item."""
    return bool(LIST_RX.match(s.lstrip()))


def _markdown_blocks(lines: list[str], indent: int = 0) -> tuple[set[int], set[int], set[int]]:
    """Return `(fenced, tables, html)` 0-based line indices after stripping leading `indent`."""
    pad = " " * indent
    base = (
        indent
        if indent and any(s.startswith(pad) for s in lines)
        else min((len(s) - len(s.lstrip(" ")) for s in lines if s.strip()), default=0)
    )
    pad = " " * base
    dedented = [s[base:] if base and s.startswith(pad) else s for s in lines]
    fenced, tables, html = markdown_block_lines(dedented, max_indent=None)
    rst_start: int | None = None
    rst_borders = 0
    for k, line in enumerate(dedented):
        if k in fenced:
            rst_start, rst_borders = None, 0
            continue
        if RST_SIMPLE_TABLE_RX.match(line):
            if rst_start is None:
                rst_start, rst_borders = k, 1
            else:
                tables.update(range(rst_start, k + 1))
                rst_borders += 1
                if rst_borders >= 3 or k + 1 >= len(dedented) or not dedented[k + 1].strip():
                    rst_start, rst_borders = None, 0
                else:
                    rst_start = k
        elif rst_start is not None and not line.strip():
            rst_start, rst_borders = None, 0
    return fenced, tables, html


def _is_markdown_block(s: str) -> bool:
    """Return True if `s` starts a Markdown/reST block (heading, quote, rule, def, target/directive, line block, admonition)."""
    st = s.strip()
    return bool(
        st.startswith((">", "!!! ", "??? ", "???+ ", '=== "', ": ", ":\t", ".. ", "| ", "__ "))
        or st in {"..", "|"}
        or ATX_HEADING.match(st)
        or THEMATIC_BREAK.match(st)
        or SETEXT_UNDERLINE.match(st)
    )


def is_table_like(s: str) -> bool:
    """Return True if s resembles a Markdown or reST table row or border line."""
    return bool(
        TABLE_RX.match(s) or TABLE_RULE_RX.match(s) or RST_GRID_TABLE_RX.match(s) or RST_SIMPLE_TABLE_RX.match(s)
    )


def is_tree_like(s: str) -> bool:
    """Return True if s contains common ASCII tree characters."""
    return any(ch in s for ch in TREE_CHARS)


def is_indented_block_line(s: str, indent: int = 4) -> bool:
    """Return True if s looks like a preformatted block indented deeper than the enclosing paragraph."""
    return (len(s) - len(s.lstrip(" ")) >= indent + 4) or s.startswith("\t")


def is_doctest_prompt(s: str) -> bool:
    """Return True if s starts a Python doctest prompt."""
    st = s.strip()
    return st == ">>>" or st.startswith(">>> ")


def _has_hard_break(s: str) -> bool:
    """Return True if s ends with an unescaped Markdown backslash hard break."""
    s = s.rstrip("\r\n")
    return (len(s) - len(s.rstrip("\\"))) % 2 == 1


def header_name(line: str) -> str | None:
    """Return canonical section header or None."""
    s = line.strip()
    if not s.endswith(":") or len(s) <= 1:
        return None
    name = s[:-1].strip()
    # Apply aliases to normalize section names
    name = SECTION_ALIASES.get(name, name)
    return name if name in SECTIONS else None


def add_header(lines: list[str], indent: int, title: str) -> None:
    """Append a section header with a blank line before it."""
    while lines and lines[-1] == "":
        lines.pop()
    if lines:
        lines.append("")
    lines.append(" " * indent + f"{title}:")


def emit_paragraphs(
    src: list[str],
    width: int,
    indent: int,
    list_indent: int | None = None,
    orphan_min: int = 1,
    block_indent: int | None = None,
) -> list[str]:
    """Wrap text while preserving lists, fenced code, tables, trees, and deeply-indented blocks."""
    out: list[str] = []
    buf: list[str] = []
    buf_indent = indent
    in_doctest = False
    list_base: int | None = None
    literal_base: int | None = None
    pre_indent = indent if block_indent is None else block_indent
    fenced, tables, html = _markdown_blocks(src, indent=indent)

    def flush():
        """Flush buffered paragraph with wrapping."""
        nonlocal buf
        if buf:
            words = _split_words(" ".join(x.strip() for x in buf))
            out.extend(wrap_words(words, width, buf_indent, min_words_per_line=orphan_min))
            buf = []

    for idx, raw in enumerate(src):
        s = raw.rstrip("\n")
        stripped = s.strip()
        if not stripped:
            flush()
            in_doctest = False
            out.append("")
            continue
        if idx in fenced:
            flush()
            in_doctest = False
            literal_base = None
            out.append(s.rstrip())
            continue
        if is_doctest_prompt(s):
            flush()
            in_doctest = True
        if in_doctest or idx in tables or idx in html or is_table_like(s) or is_tree_like(s) or _is_markdown_block(s):
            if stripped.startswith((": ", ":\t")) and buf:
                out.extend(x.rstrip() for x in buf)  # keep preceding definition-list term lines intact
                buf = []
            else:
                flush()
            out.append(s.rstrip())
            if (
                stripped.startswith(".. ")
                or stripped == ".."
                or ((stripped.startswith("| ") or stripped == "|") and idx not in tables and not is_table_like(s))
            ):
                literal_base = len(s) - len(s.lstrip(" "))
            continue
        lead = len(s) - len(s.lstrip(" "))
        if literal_base is not None:
            if lead > literal_base:
                flush()
                out.append(s.rstrip())
                continue
            literal_base = None
        if is_list_item(s) and (list_base is not None or not is_indented_block_line(s, pre_indent)):
            flush()
            list_base = lead if list_base is None else min(list_base, lead)
            out.append((" " * (list_indent + lead - list_base) + stripped) if list_indent is not None else s.rstrip())
            if stripped.endswith("::"):
                literal_base = lead
            continue
        if list_base is not None and lead > list_base:
            target = (list_indent + lead - list_base) if list_indent is not None else lead
            if lead >= list_base + 4:
                flush()
                out.append(" " * target + stripped)
                continue
        elif is_indented_block_line(s, pre_indent) or (not buf and list_base is None and lead >= pre_indent + 2):
            flush()
            out.append(s.rstrip())
            continue
        else:
            list_base = None
            target = indent
        if buf and target != buf_indent:
            flush()
        buf_indent = target
        buf.append(s)
        if stripped.endswith("::"):
            literal_base = lead
        elif _has_hard_break(s):
            flush()
    flush()
    while out and out[-1] == "":
        out.pop()
    return out


def parse_sections(text: str, indent: int = 0) -> dict[str, list[str]]:
    """Parse Google-style docstring into sections."""
    parts = {k: [] for k in ("summary", "description", *SECTIONS)}
    cur = "summary"
    lines = text.splitlines()
    scan_lines = (
        [" " * indent + lines[0], *lines[1:]]
        if indent and lines and lines[0] and not lines[0].startswith(" ")
        else lines
    )
    fenced, _, html = _markdown_blocks(scan_lines, indent=indent)
    protected = fenced | html
    if 0 in protected and scan_lines is not lines:
        lines[0] = scan_lines[0]
    for idx, raw in enumerate(lines):
        line = raw.rstrip("\n")
        in_protected = idx in protected
        if in_protected and cur == "summary":
            cur = "description"
        if not in_protected and (h := header_name(line)):
            cur = h
            continue
        if not line.strip():
            if not in_protected and cur == "summary" and parts["summary"]:
                cur = "description"
            if parts[cur]:
                parts[cur].append("")
            continue
        parts[cur].append(line)
    return parts


def looks_like_param(s: str) -> bool:
    """Heuristic: True if line looks like a 'name: desc' param without being a list item."""
    if is_list_item(s) or ":" not in s:
        return False
    head = s.split(":", 1)[0].strip()
    return False if head in URLS else bool(head)


def iter_items(lines: list[str]) -> list[list[str]]:
    """Group lines into logical items separated by next param-like line."""
    items, i, n = [], 0, len(lines)
    while i < n:  # every item starts on a non-blank line: sections never start blank and items end before one
        item = [lines[i]]
        indent = len(lines[i]) - len(lines[i].lstrip()) if ":" in lines[i] else float("inf")  # head unfinished
        i += 1
        while i < n:
            st = lines[i].strip()
            deeper = len(lines[i]) - len(lines[i].lstrip()) > indent  # deeper lines continue the item
            if st and looks_like_param(st) and (not deeper or TYPED_PARAM_RX.match(st)):
                break
            item.append(lines[i])
            i += 1
        items.append(item)
    return items


def format_structured_block(lines: list[str], width: int, base: int) -> list[str]:
    """Format Args/Returns/etc.; continuation at base+4, lists at base+8."""
    out: list[str] = []
    cont, lst = base + 4, base + 8
    for item in iter_items(lines):
        first = item[0].strip()
        name, desc = ([*first.split(":", 1), ""])[:2]
        name, desc = name.strip(), desc.strip()
        had_colon = ":" in first
        if not name or (" " in name and "(" not in name and ")" not in name):
            out.extend(emit_paragraphs(item, width, cont, lst, orphan_min=2))
            continue
        # Join continuation lines that aren't new paragraphs into desc
        parts = [desc] if desc else []
        fenced, tables, html = _markdown_blocks(item[1:], indent=cont + 4)
        protected = fenced | tables | html
        tail, i = [], 1
        while i < len(item):
            line = item[i].strip()
            if (
                not line
                or _has_hard_break(item[i - 1])
                or is_list_item(item[i])
                or (i - 1) in protected
                or is_table_like(item[i])
                or is_doctest_prompt(item[i])
                or _is_markdown_block(item[i])
                or (i + 1 < len(item) and item[i + 1].strip().startswith((": ", ":\t")))
            ):
                tail = item[i:]
                break
            parts.append(line)
            i += 1
        else:
            tail = []
        desc = " ".join(parts)
        head = " " * cont + (f"{name}: " if (desc or had_colon) else name)
        out.extend(wrap_hanging(head, desc, width, cont + 4))
        if tail and (body := emit_paragraphs(tail, width, cont + 4, lst, orphan_min=2, block_indent=cont)):
            out.extend(body)
    return out


def detect_opener(original_literal: str) -> tuple[str, str]:
    """Return (prefix, quotes) from the original string token safely."""
    s = original_literal.lstrip()
    body = s.lstrip("rRuUbBfF")
    keep = "".join(ch for ch in s[: len(s) - len(body)] if ch in "rRuU")
    return keep, body[:3] if body[:3] in ('"""', "'''") else '"""'


def format_google(text: str, indent: int, width: int, quotes: str, prefix: str, start_newline: bool) -> str:
    """Format multi-line Google-style docstring with start_newline controlling summary placement."""
    p = parse_sections(text, indent)
    opener = prefix + quotes
    out: list[str] = []

    if p["summary"]:
        summary_text = " ".join(x.strip() for x in p["summary"]).strip()
        if summary_text and summary_text[-1] not in ".!?":
            summary_text += "."

        if start_newline:
            # Force newline: opener, blank line, then summary
            out.append(opener)
            # out.append("")
            out.extend(emit_paragraphs([summary_text], width, indent, list_indent=indent, orphan_min=1))
        else:
            # Force inline: summary on same line as opener, continuation lines wrapped to full width
            lines = wrap_hanging(" " * indent + opener, summary_text, width, indent)
            lines[0] = lines[0][indent:]
            out.extend(lines)
    else:
        out.append(opener)

    if any(x.strip() for x in p["description"]):
        if p["summary"]:
            out.append("")
        out.extend(emit_paragraphs(p["description"], width, indent, list_indent=indent, orphan_min=1))

    has_content = bool(p["summary"]) or any(x.strip() for x in p["description"])
    for sec in ("Args", "Attributes", "Methods", "Returns", "Yields", "Raises"):
        if any(x.strip() for x in p[sec]):
            if has_content:
                add_header(out, indent, sec)
            else:
                out.append(" " * indent + f"{sec}:")
                has_content = True
            out.extend(format_structured_block(p[sec], width, indent))

    for sec in ("Examples", "Notes", "References"):
        if any(x.strip() for x in p[sec]):
            add_header(out, indent, sec)
            out.extend(x.rstrip() for x in p[sec])

    while out and out[-1] == "":
        out.pop()
    out.append(" " * indent + quotes)
    return "\n".join(out)


def likely_docstring_style(text: str) -> str:
    """Return 'google' | 'numpy' | 'rest' | 'epydoc' | 'unknown' for docstring text."""
    t = "\n".join(line.rstrip() for line in text.strip().splitlines())
    if RST_FIELD_RX.search(t):
        return "rest"
    if EPYDOC_RX.search(t):
        return "epydoc"
    if NUMPY_UNDERLINE_SECTION_RX.search(t):
        return "numpy"
    return "google" if GOOGLE_SECTION_RX.search(t) else "unknown"


def format_docstring(
    content: str, indent: int, width: int, quotes: str, prefix: str, start_newline: bool = False
) -> str:
    """Single-line if short/sectionless/no-lists; else Google-style; preserve quotes/prefix."""
    if not content or not content.strip():
        return f"{prefix}{quotes}{quotes}"
    text = content.strip()
    if "\n" not in text and not is_list_item(text):
        words = _split_words(text)
        core = words[0].rstrip(".") if words else ""  # ignore terminal dots so only interior ones mark identifiers
        if core.islower() and not any(c in core for c in "_./`("):
            words[0] = words[0][0].upper() + words[0][1:]
        out = " ".join(words)
        if out and out[-1] not in ".!?":
            out += "."
        return f"{prefix}{quotes}{out}{quotes}"
    raw_lines = content.splitlines()
    while raw_lines and not raw_lines[0].strip():
        raw_lines.pop(0)
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()
    return format_google("\n".join(raw_lines), indent, width, quotes, prefix, start_newline)


class Visitor(ast.NodeVisitor):
    """Collect docstring replacements for classes and functions."""

    def __init__(self, src: list[str], width: int = 120, start_newline: bool = False):
        """Init with source lines, target width, and start_newline flag."""
        self.src, self.width, self.repl, self.start_newline = src, width, [], start_newline

    def visit_Module(self, node):
        """Skip module docstring; visit children."""
        self.generic_visit(node)

    def _visit_def(self, node):
        """Handle a class or function docstring and recurse into children."""
        self._handle(node)
        self.generic_visit(node)

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _visit_def

    def _handle(self, node):
        """If first stmt is a string expr, schedule replacement."""
        doc = ast.get_docstring(node, clean=False)  # None unless the first statement is a string literal
        if not doc or likely_docstring_style(doc) in NON_GOOGLE:
            return
        expr = node.body[0]
        sl, el = expr.lineno - 1, expr.end_lineno - 1
        # AST columns are UTF-8 byte offsets; convert them to str indices
        sc = len(self.src[sl].encode()[: expr.col_offset].decode())
        ec = len(self.src[el].encode()[: expr.end_col_offset].decode())
        original = (
            self.src[sl][sc:ec]
            if sl == el
            else "\n".join([self.src[sl][sc:], *self.src[sl + 1 : el], self.src[el][:ec]])
        )
        prefix, quotes = detect_opener(original)
        body = original.lstrip().lstrip("rRuUbBfF")
        # Extract raw source text so escape sequences (e.g. \\, \"\"\") are preserved rather than evaluated by AST
        if body[:3] in ('"""', "'''") and body.endswith(body[:3]) and len(body) >= 6:
            raw_content = body[3:-3]
        elif (
            body[:1] in ('"', "'")
            and body.endswith(body[:1])
            and len(body) >= 2
            and not any(x in body[1:-1] for x in ("\\", quotes, body[:1]))
        ):
            raw_content = body[1:-1]
        else:
            return
        if "r" not in prefix.lower() and [c for c in raw_content if c.isspace()] != [c for c in doc if c.isspace()]:
            return  # preserve non-raw docstrings whose escapes encode or strip whitespace/line breaks
        formatted = format_docstring(raw_content, sc, self.width, quotes, prefix, self.start_newline)
        if formatted.strip() != original.strip():
            try:
                ast.parse(formatted)  # never emit a literal that introduces a SyntaxError
            except SyntaxError:
                return
            self.repl.append((sl, el, sc, ec, formatted))


def format_python_file(text: str, width: int = 120, start_newline: bool = False) -> str:
    """Return source with reformatted docstrings; on failure, return original."""
    s = text
    if not s.strip():
        return s
    if ('"""' not in s and "'''" not in s) or ("def " not in s and "class " not in s and "async def " not in s):
        return s
    try:
        tree = ast.parse(s)
    except SyntaxError:
        return s
    src = re.split(r"\r\n?|\n", s)  # the tokenizer's line breaks; splitlines() also splits on \f and U+2028
    v = Visitor(src, width, start_newline=start_newline)
    v.visit(tree)
    if not v.repl:
        return s  # unchanged files keep their exact bytes, including CRLF or CR line endings
    for sl, el, sc, ec, rep in reversed(v.repl):
        if sl == el:
            src[sl] = src[sl][:sc] + rep + src[sl][ec:]
        else:
            nl = rep.split("\n")
            nl[0] = src[sl][:sc] + nl[0]
            nl[-1] += src[el][ec:]
            src[sl : el + 1] = nl
    return "\n".join(src)


def iter_py_files(paths: list[Path]) -> list[Path]:
    """Expand input paths to unique *.py files, pruning common env/build/cache dirs."""
    out: list[Path] = []
    for p in paths:
        if p.is_file() and p.suffix == ".py":
            out.append(p)
        elif p.is_dir():
            for root, dirs, files in os.walk(p, followlinks=False):
                dirs[:] = sorted(
                    d
                    for d in dirs
                    if d not in COMMON_EXCLUDED_DIRS
                    and not d.endswith(".egg-info")
                    and not (Path(root) / d).is_symlink()
                )
                out.extend(Path(root) / f for f in sorted(files) if f.endswith(".py") and (Path(root) / f).is_file())
    return list(dict.fromkeys(sorted(out)))


def _process_file_worker(path: Path, width: int, check: bool, start_newline: bool) -> tuple[str, int, str]:
    """Worker: returns (path, status, msg). status: 0 unchanged, 1 changed, 2 error."""
    try:
        orig = path.read_text(encoding="utf-8")
        fmt = format_python_file(orig, width, start_newline=start_newline)
        if check:
            return (str(path), 1 if orig != fmt else 0, "")
        if orig != fmt:
            path.write_text(fmt, encoding="utf-8")
            return (str(path), 1, "")
        return (str(path), 0, "")
    except Exception as e:
        return (str(path), 2, f"{e}")


def run(files: list[Path], width: int, check: bool, start_newline: bool, workers: int) -> tuple[int, int]:
    """Run processing serially or in parallel; returns (changed, errors)."""

    def _iter_results():
        if workers <= 1 or len(files) <= 1:
            for f in files:
                yield _process_file_worker(f, width, check, start_newline)
        else:
            with ProcessPoolExecutor(max_workers=workers) as ex:
                for fut in as_completed(ex.submit(_process_file_worker, f, width, check, start_newline) for f in files):
                    yield fut.result()

    changed = errors = 0
    for p, status, msg in _iter_results():
        if status == 1:
            print(f"  {p}")
            changed += 1
        elif status == 2:
            print(f"  ❌ {p}: {msg}")
            errors += 1
    return changed, errors


def parse_cli(argv: list[str]) -> tuple[list[Path], int, bool, bool]:
    """Parse CLI flags (`--check`, `--start-newline`, `--line-width=N`) and target paths."""
    width, check, paths, start_newline = 120, False, [], False
    for a in argv:
        if a == "--check":
            check = True
        elif a == "--start-newline":
            start_newline = True
        elif a.startswith("--line-width="):
            try:
                width = int(a.split("=", 1)[1])
            except ValueError:
                pass
        else:
            paths.append(Path(a))
    return paths, width, check, start_newline


def main() -> None:
    """CLI entry point."""
    args = sys.argv[1:]
    if not args:
        print("Usage: format_python_docstrings.py [--check] [--start-newline] [--line-width=120] <files_or_dirs...>")
        return
    paths, width, check, start_newline = parse_cli(args)
    files = iter_py_files(paths)
    if not files:
        print("⚠️ No Python files found")
        return
    workers = min(8, len(files), os.cpu_count() or 1)
    root = paths[0].resolve() if paths else Path.cwd().resolve()
    t0 = time.time()
    plural = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"
    print(
        f"{'🔍 Checking' if check else '🔧 Formatting'} {plural(len(files), 'file')} in {root} with {plural(workers, 'worker')}"
    )
    changed, nerr = run(files, width, check, start_newline, workers)
    dur, unchanged = time.time() - t0, len(files) - changed - nerr
    parts = (
        ([f"{plural(changed, 'file')} {'would be reformatted' if check else 'reformatted'}"] if changed else [])
        + ([f"{plural(unchanged, 'file')} left unchanged"] if unchanged > 0 or not changed else [])
        + ([plural(nerr, "error")] if nerr else [])
    )
    print(f"✅ {', '.join(parts)} ({dur:.1f}s)")
    if changed and check:
        sys.exit(1)


if __name__ == "__main__":
    main()
