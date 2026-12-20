# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import bisect
import os
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib import parse

import requests

# Common directories to exclude when traversing file trees (used by the Python docstring formatter)
COMMON_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "env",
        ".env",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".tox",
        ".nox",
        ".eggs",
        "eggs",
        ".idea",
        ".vscode",
        "node_modules",
        "site-packages",
        "build",
        "dist",
    }
)

# Patterns for files that should be skipped in PR summaries and reviews (lock files, generated, minified, etc.)
SKIP_PATTERNS = (
    re.compile(r"(^|/)(?:dist|build|generated|vendor|node_modules|coverage)/"),  # Generated/vendored/coverage dirs
    *(
        re.compile(pattern, re.IGNORECASE)
        for pattern in (
            r"(?:\.lock|-lock\.(?:json|ya?ml))$",  # Lock files (uv.lock, yarn.lock, poetry.lock, package-lock.json)
            r"\.(?:min|bundle)\.(?:js|css)$",  # Minified / bundled assets
            r"(?:\.pb|_pb2|_pb2_grpc)\.py$",  # Proto generated
            r"\.(svg|png|jpe?g|gif|ico|webp|avif|heic|heif|tiff?|bmp|eps|raw|cr2|nef|arw|dng|psd|ai|xcf)$",  # Images
            r"\.(woff2?|ttf|eot|otf)$",  # Fonts
            r"\.(mp4|webm|mov|avi|mkv|wmv|flv|m4v|3gp|mpeg|mpg|ogv|mts)$",  # Videos
            r"\.(mp3|wav|ogg|flac|aac|m4a|wma|opus|aiff?)$",  # Audio
            r"\.(pdf|doc|docx|xls|xlsx|ppt|pptx|odt|ods|odp|rtf|epub)$",  # Documents
            r"\.(zip|tar|gz|tgz|bz2|xz|rar|7z|cab|iso|dmg)$",  # Archives
            r"\.(exe|dll|so|dylib|bin|o|a|lib|pyc|pyo|class|jar|war|whl|egg)$",  # Binaries
            r"\.(db|sqlite|sqlite3|mdb|pkl|pickle|npy|npz|h5|hdf5|parquet|arrow|feather)$",  # Data/Database
            r"\.(pt|pth|onnx|pb|tflite|mlmodel|safetensors|ckpt|weights|model)$",  # ML Models
            r"\.generated\.",  # Common generated file pattern
        )
    ),
)

# Regex to extract file path from git diff header (handles quoted paths with spaces/renames)
DIFF_FILE_PATTERN = re.compile(r' "?b/(.+?)"?$')
_GIT_UNESCAPE = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}

REQUESTS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Language": "en-US,en;q=0.9,es;q=0.8,zh-CN;q=0.7,zh;q=0.6",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "sec-ch-ua": '"Chromium";v="132", "Google Chrome";v="132", "Not_A Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-User": "?1",
    "Sec-Fetch-Dest": "document",
}
ACTIONS_CREDIT = "<sub>Made with ❤️ by [Ultralytics Actions](https://www.ultralytics.com/actions)</sub>"
SUMMARY_MARKER = "## 🛠️ PR Summary"
# The App's own summary block: its heading at a line start followed by the credit (whose link has changed over time)
SUMMARY_BLOCK = re.compile(rf"^{re.escape(SUMMARY_MARKER)}\s+<sub>Made with ❤️ by \[Ultralytics Actions\]", re.MULTILINE)
DEAD_HTTP_CODES = frozenset({404, 410})  # definitive, unlike transient bad codes
BAD_HTTP_CODES = frozenset(
    {
        204,  # No content
        # 403,  # Forbidden - client lacks permission to access the resource (commented as works in browser typically)
        404,  # Not Found - requested resource doesn't exist
        405,  # Method Not Allowed - HTTP method not supported for this endpoint
        406,  # Not Acceptable - server can't generate response matching client's acceptable headers
        410,  # Gone - resource permanently removed
        500,  # Internal Server Error - server encountered an error
        502,  # Bad Gateway - upstream server sent invalid response
        503,  # Service Unavailable - server temporarily unable to handle request
        504,  # Gateway Timeout - upstream server didn't respond in time
        525,  # Cloudflare handshake error
    }
)

URL_ERROR_LIST = {  # automatically reject these URLs (important: replace spaces with '%20')
    "https://blog.research.google/search/label/Spam%20and%20Abuse",
    "https://blog.research.google/search/label/Adversarial%20Attacks",
    "https://www.microsoft.com/en-us/security/business/ai-machine-learning-security",
    "https://about.netflix.com/en/news/netflix-recommendations-beyond-the-5-stars-part-1",
    "https://about.netflix.com/en/news/netflix-research-recommendations",
}

URL_IGNORE_LIST = {  # use a set (not frozenset) to update with possible private GitHub repos
    "localhost",
    "127.0.0",
    ":5000",
    ":3000",
    ":8000",
    ":8080",
    ":6006",
    "MODEL_ID",
    "API_KEY",
    "url",
    "example",
    "mailto:",
    "linkedin.com",
    "twitter.com",
    "ftc.gov",  # answers non-browser clients with 404 even for live pages
    "https://x.com",  # do not use just 'x' as this will catch other domains like netflix.com
    "storage.googleapis.com",  # private GCS buckets
    "{",  # possible Python fstring
    "(",  # breaks pattern matches
    ")",
    "api.",  # ignore api endpoints
}
REDIRECT_START_IGNORE_LIST = frozenset(
    {
        "{",  # possible f-string
        "}",  # possible f-string
        "https://youtu.be",
        "bit.ly",
        "ow.ly",
        "shields.io",
        "badge",
        "ultralytics.com/actions",
        "ultralytics.com/bilibili",
        "ultralytics.com/images",
        "ultralytics.com/app-install",
        "ultralytics.com/assets",
        "app.gong.io/call?",
        "docs.openvino.ai",
        "/raw/",  # GitHub images
        ".slack.com",  # Slack URLs to private channels
        "https://maps.app.goo.gl/nxB8YygRQeXSS9G18",  # Ultralytics Madrid office - Cra de San Jeronimo 15
        "https://maps.app.goo.gl/9sdE3KrQVwc2shb86",  # Ultralytics London office - 50 York Way
    }
    | URL_IGNORE_LIST
)
REDIRECT_END_IGNORE_LIST = frozenset(
    {
        "/es/",
        "/us/",
        "en-us",
        "es-es",
        "/latest/",
        "/dev/",  # unstable development docs
        ".appspot.com",  # app-hosting origin behind a vanity domain
        ":text",  # ignore text-selection links due to parsing complications
        ":443",  # https://getcruise.com/ -> https://www.gm.com:443/innovation/path-to-autonomous
        "404",
        "notfound",
        "unsupported",  # https://labs.google/fx/tools/video-fx/unsupported-country
        "authorize",  # nature articles like https://idp.nature.com/authorize?response_type=cookie&client...
        "credential",
        "login",
        "consent",
        "verify",
        "/signin",
        "latex.codecogs.com",
        "svg.image",
        "?view=azureml",
        "redirect",
        "https://code.visualstudio.com/",  # errors
        "?rdt=",  # problems with reddit redirecting to https://www.reddit.com/r/ultralytics/?rdt=48616
        "githubusercontent.com",  # Prevent replacement with temporary signed GitHub asset URLs
        "boxcloud.com",  # Box shared links redirect to expiring download URLs
    }
)
REDIRECT_END_REJECT_PATTERNS = (  # (destination pattern, reject only when the start URL does not match it too)
    (re.compile(r"(?i)[?&](?:Expires|Signature|X-Amz-Signature|token)="), False),  # signed CDN URL
    (re.compile(r"(?i)[?&](?:session_sync_attempted|continue|state|code)="), True),  # auth handshake
    (re.compile(r"(?i)^[^?#]*/(?:en|[a-z]{2}-(?:[a-z]{2}|euro))(?=[/?#]|$)|[?&](?:gl|hl)="), True),  # locale, geo
    (re.compile(r"(?i)[?&](?:utm_\w+|ref|source)="), True),  # tracking params
    (re.compile(r"^https?://[^/?#]+/[^/?#]*(?:/[^/?#]*)*?/([^/?#]+)/\1(?=[/?#]|$)"), True),  # duplicated segment
)
CODE_PATTERN = re.compile(r"^[ \t>]*(`{3,}|~{3,}).*?^[ \t>]*\1|`[^`\n]+`", re.DOTALL | re.MULTILINE)  # fenced, inline
FENCE_OPEN = re.compile(r"^((?:[ \t]*(?:>|(?:[-*+]|\d{1,9}[.)])[ \t]))*)( *)(`{3,}|~{3,})")
FENCE_CLOSE = re.compile(r"^( *)(`{3,}|~{3,})[ \t\r]*$")
LIST_MARKER = re.compile(r"^([ ]*)(?:[-*+]|\d{1,9}[.)])([ ]+|$)")
SINGLE_QUOTE = re.compile(r"^ {0,3}> ?")
BARE_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})")
QUOTE_BREAK = re.compile(
    r"^(?:[ \t]*$| {0,3}(?:>|#{1,6}(?:[ \t]|$)|(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$|(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)))"
)
SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
THEMATIC_BREAK = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
LINK_REF_DEF = re.compile(r"^ {0,3}\[[^\]]+\]:[ \t]*\S")
HTML_RAW_OPEN = re.compile(r"^ {0,3}<(pre|script|style|textarea)(?:[ \t/>]|$)", re.IGNORECASE)
HTML_RAW_TAGS = frozenset({"script", "style", "textarea"})
HTML_BLOCK_MASK_TAGS = frozenset({"blockquote", "pre"})
HTML_BLOCK_OPEN = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t/>]|$)",
    re.IGNORECASE,
)
HTML_TAG_NAME = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9-]*)(?=[ \t\r\n/>])")
HTML_MASKED_CLOSE = {
    tag: re.compile(rf"</{tag}[ \t\r\n]*>", re.IGNORECASE)
    for tag in ("pre", "code", "blockquote", "del", "script", "style", "textarea")
}
AUTOLINK = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>")
INLINE_LINK_DEST = re.compile(
    r"\]\((?:<[^<>\r\n]*>|(?:[^\s()<>]|\([^\s()<>]*\))+)(?:[ \t]+(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|\([^()\r\n]*\)))?\)"
)
ATX_HEADING = re.compile(r"^(?: {0,3}|[ ]*(?:[-*+]|\d{1,9}[.)]) {1,4})#{1,6}(?:[ \t]|$)")
BLOCK_START = re.compile(
    r"^(?:[ \t]*$| {0,3}(?:>|#{1,6}(?:[ \t]|$)|(?:(?:=+|-{1,2})[ \t]*|(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$)|[ ]*(?:[-*+]|\d{1,9}[.)])[ ]+)"
)
ASCII_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
URL_PATTERN = re.compile(
    r"\[(?P<md_text>[^]]+)]\((?P<md_url>[^)\s]+)(?:\s+\"[^\"]*\")?\)"  # Markdown links [text](url "title")
    r"|"
    r"(?P<plain_url>"  # Start capturing group for plaintext URLs
    r"(?:https?://)?"  # Optional http:// or https://
    r"(?:www\.)?"  # Optional www.
    r"(?:[\w.-]+)?"  # Optional domain name and subdomains
    r"\.[a-zA-Z]{2,}"  # TLD
    r"(?:/[^\s\"')\]<>、。，；：！？（）「」『』【】〈〉《》｡､]*)?"  # Optional path, ending at CJK punctuation
    r")"
)


def split_pr_summary(body: str) -> tuple[str, str]:
    """Split a PR body before the App's last summary block, so an author's own matching heading is never cut."""
    starts = [m.start() for m in SUMMARY_BLOCK.finditer(body or "")]
    return (body[: starts[-1]], body[starts[-1] :]) if starts else (body or "", "")


def is_fence_close(line: str, char: str, length: int, max_indent: int):
    """Return the closing fence match when `line` closes a fence with `char`, `length`, and `max_indent`."""
    close = FENCE_CLOSE.match(line.expandtabs(4))
    return (
        close
        if close and close.group(2)[0] == char and len(close.group(2)) >= length and len(close.group(1)) <= max_indent
        else None
    )


def _list_content_col(raw: str, base: int, *, allow_empty: bool = True) -> int | None:
    """Return the CommonMark content column if `raw` opens a list item within 3 spaces of `base`, else None."""
    if THEMATIC_BREAK.match(raw):
        return None
    if (m := LIST_MARKER.match(raw)) and len(m.group(1)) <= base + 3:
        rest = raw[m.end() :]
        if not allow_empty and not rest.strip():
            return None
        if not m.group(2):
            return m.end() + 1  # bare marker at EOL reserves 1 space for its CommonMark content column
        return m.end() - len(m.group(2)) + 1 if not rest.strip() or len(m.group(2)) > 4 else m.end()
    return None


def _consume_list_markers(raw: str, list_cols: list[int], *, allow_empty: bool = True) -> int:
    """Push CommonMark list content columns for leading list markers on `raw`, returning content start index."""
    off = 0
    while (
        col := _list_content_col(
            raw[off:], (list_cols[-1] if list_cols else 0) - off, allow_empty=allow_empty or off > 0
        )
    ) is not None:
        off += col
        list_cols.append(off)
    return off


def _is_standalone_html_tag(s: str) -> bool:
    """Return True if `s` is a CommonMark Type 7 HTML block opener (single complete HTML tag, trailing spaces only)."""
    stripped = s.lstrip(" ")
    if len(s) - len(stripped) > 3 or not stripped.startswith("<") or AUTOLINK.match(stripped):
        return False
    end, _ = _html_tag_end(stripped, 0, len(stripped))
    return bool(end) and not stripped[end:].strip(" \t\r")


def _html_block_closer(s: str, *, allow_type7: bool = False) -> re.Pattern | str | None:
    """Return closing pattern/token for a CommonMark HTML block (types 1-7), `""` for blank-ended, or None."""
    stripped = s.lstrip(" ")
    if len(s) - len(stripped) > 3:
        return None
    if m := HTML_RAW_OPEN.match(s):
        return HTML_MASKED_CLOSE[m.group(1).lower()]
    if stripped.startswith("<!--"):
        return "<!--"
    if stripped.startswith("<?"):
        return "?>"
    if stripped.startswith("<![CDATA["):
        return "]]>"
    if len(stripped) >= 3 and stripped.startswith("<!") and "A" <= stripped[2] <= "Z":
        return ">"
    if HTML_BLOCK_OPEN.match(s) or (allow_type7 and _is_standalone_html_tag(s)):
        return ""
    return None


def _html_block_close_end(line: str, closer: re.Pattern | str) -> int:
    """Return exclusive end index where `line` closes an HTML block with `closer`, or -1 if unclosed."""
    if isinstance(closer, re.Pattern):
        return m.end() if (m := closer.search(line)) else -1
    return (idx + len(closer)) if (idx := line.find(closer)) != -1 else -1


def _html_block_end(lines: list[str], start: int, closer: re.Pattern | str, container_col: int) -> tuple[int, int]:
    """Return `(end_line, close_col)` for an HTML block starting at `start` within `container_col`."""
    n = len(lines)
    if closer == "":
        end = start
        while end + 1 < n:
            nxt = lines[end + 1].rstrip("\r").expandtabs(4)
            if not nxt.strip() or (container_col and len(nxt) - len(nxt.lstrip(" ")) < container_col):
                break
            end += 1
        return end, -1
    if closer == "<!--":
        raw = lines[start]
        if _unclosed_html_comment(raw[raw.find("<!--") :]) == -1:
            return start, -2
        end = start
        while end + 1 < n:
            nxt_raw = lines[end + 1]
            nxt = nxt_raw.rstrip("\r").expandtabs(4)
            if container_col and nxt.strip() and len(nxt) - len(nxt.lstrip(" ")) < container_col:
                return end, -1
            end += 1
            if (pos := nxt_raw.find("-->")) != -1 and _unclosed_html_comment(nxt_raw[pos + 3 :]) == -1:
                return end, pos + 3
        return end, -1
    if (pos := _html_block_close_end(lines[start], closer)) != -1:
        return start, pos
    end = start
    while end + 1 < n:
        nxt_raw = lines[end + 1]
        nxt = nxt_raw.rstrip("\r").expandtabs(4)
        if container_col and nxt.strip() and len(nxt) - len(nxt.lstrip(" ")) < container_col:
            return end, -1
        end += 1
        if (pos := _html_block_close_end(nxt_raw, closer)) != -1:
            return end, pos
    return end, -1


def iter_markdown_fences(lines: list[str], max_indent: int | None = 3):
    """Yield `(start, end, prefix, indent, marker, tag, close)` for each fenced block in `lines`."""
    i, n, list_cols, empty_list, can_indent = 0, len(lines), [], False, True
    while i < n:
        raw = lines[i].rstrip("\r")
        expanded = raw.expandtabs(4)
        if not expanded.strip():
            if empty_list and list_cols:
                list_cols.pop()
            empty_list, can_indent = False, True
            i += 1
            continue
        lead = len(expanded) - len(expanded.lstrip(" "))
        while list_cols and lead < list_cols[-1]:
            list_cols.pop()
            empty_list = False
        base = list_cols[-1] if list_cols else 0
        if not can_indent and lead <= base + 3 and SETEXT_UNDERLINE.match(expanded[base:]):
            empty_list, can_indent = False, True
            i += 1
            continue
        if can_indent and lead >= base + 4 and max_indent is not None:
            empty_list = False
            i += 1
            continue
        prev_can_indent = can_indent
        probe_cols = list_cols.copy()
        off = _consume_list_markers(expanded, probe_cols, allow_empty=prev_can_indent)
        content = expanded[off:]
        content_lead = len(content) - len(content.lstrip(" ")) - (0 if off else base)
        next_empty = bool(off) and not content.strip()
        rel_content = content[base:] if not off else content
        if (
            content_lead <= 3
            and (closer := _html_block_closer(rel_content, allow_type7=prev_can_indent or bool(off))) is not None
        ):
            end, _ = _html_block_end(lines, i, closer, probe_cols[-1] if probe_cols else 0)
            list_cols, empty_list, can_indent = probe_cols, False, True
            i = end + 1
            continue
        opened = FENCE_OPEN.match(expanded)
        if not opened or (opened.group(3)[0] == "`" and "`" in expanded[opened.end() :]):
            list_cols, empty_list = probe_cols, next_empty
            can_indent = next_empty or (
                content_lead <= 3
                and bool(
                    ATX_HEADING.match(rel_content)
                    or THEMATIC_BREAK.match(rel_content)
                    or content.lstrip(" ").startswith(">")
                )
            )
            i += 1
            continue
        prefix, indent, marker, tag = (
            opened.group(1),
            opened.group(2),
            opened.group(3),
            expanded[opened.end() :].strip(),
        )
        base = list_cols[-1] if (list_cols and not prefix) else 0
        fence_indent = len(indent) - base - (1 if prefix.endswith(">") and indent.startswith(" ") else 0)
        if max_indent is not None and fence_indent > max_indent:
            empty_list, can_indent = False, False
            i += 1
            continue
        list_cols, empty_list, can_indent = probe_cols, False, True
        quotes = prefix.count(">")
        quote_rx = re.compile(rf"^(?:[ \t]*>){{{quotes}}}[ \t]?") if quotes else None
        if prefix:
            container_col = len(quote_rx.sub("", prefix)) if quotes else (probe_cols[-1] if probe_cols else len(prefix))
        elif max_indent is None:
            container_col = max(base, (len(indent) // 4) * 4)
        else:
            container_col = base
        close_max = container_col + 3
        container_min = container_col if (not quotes and container_col > 0) else 0
        end, close = i + 1, None
        while end < n:
            candidate = lines[end].rstrip("\r").expandtabs(4)
            if quote_rx:
                stripped = quote_rx.sub("", candidate)
                if stripped == candidate:  # exited blockquote container before any closing fence
                    break
                candidate = stripped
            if container_min and candidate.strip() and len(candidate) - len(candidate.lstrip(" ")) < container_min:
                break  # exited list/indented container before any closing fence
            if close := is_fence_close(candidate, marker[0], len(marker), close_max):
                break
            end += 1
        if close:
            yield i, end, prefix, indent, marker, tag, close
            i = end + 1
        elif (quotes or container_min) and end < n:
            yield i, end - 1, prefix, indent, marker, tag, None
            i = end
        else:
            yield i, n - 1, prefix, indent, marker, tag, None
            break


def _close_code_span(text: str, i: int, limit: int) -> tuple[int, int]:
    """Given `text[i] == '`'`, return `(next_pos, matched_end)` where `matched_end == 0` if unclosed."""
    j = i
    while j < limit and text[j] == "`":
        j += 1
    ticks, k = j - i, j
    while k < limit:
        if text[k] == "`":
            e = k
            while e < limit and text[e] == "`":
                e += 1
            if e - k == ticks:
                return e, e
            k = e
        else:
            k += 1
    return j, 0


def _is_table_delim(s: str) -> bool:
    """Return True if `s` is a GFM table delimiter row (contains `|` and `-` with only table delimiter chars)."""
    return "|" in s and "-" in s and not s.strip(" \t|:-") and not LIST_MARKER.match(s)


def _html_tag_end(text: str, i: int, limit: int) -> tuple[int, str]:
    """Return `(end_index, open_tag_name)` for an HTML tag/autolink at `i` before `limit`, or `(0, "")`."""
    if m := AUTOLINK.match(text, i, limit):
        return m.end(), ""
    if not (m := HTML_TAG_NAME.match(text, i, limit)):
        return 0, ""
    j, quote = m.end(), ""
    while j < limit:
        ch = text[j]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in {'"', "'"}:
            quote = ch
        elif ch == ">":
            open_name = "" if m.group(1) or text[i:j].rstrip().endswith("/") else m.group(2).lower()
            return j + 1, open_name
        elif ch == "<":
            return 0, ""
        j += 1
    return 0, ""


def _html_container_end(text: str, start: int, tag: str, limit: int) -> int:
    """Return exclusive end index of a masked HTML container (`tag`) opened at `start`, up to `limit`."""
    close_rx = HTML_MASKED_CLOSE[tag]
    if tag in HTML_RAW_TAGS:
        m = close_rx.search(text, start, limit)
        return m.end() if m else limit
    pos, depth = start, 1
    while pos < limit and (lt := text.find("<", pos, limit)) != -1:
        if text.startswith("<!--", lt):
            end = text.find("-->", lt + 4, limit)
            pos = end + 3 if end != -1 else limit
            continue
        if cm := close_rx.match(text, lt, limit):
            depth -= 1
            pos = cm.end()
            if depth == 0:
                return pos
            continue
        tag_end, open_name = _html_tag_end(text, lt, limit)
        if tag_end:
            if open_name == tag:
                depth += 1
            pos = tag_end
        else:
            pos = lt + 1
    return limit


def _inline_block_end(
    text: str, pos: int, line_starts: list[int], table_lines: set[int], raw_html_lines: set[int]
) -> int:
    """Return exclusive end index of the CommonMark inline block (table cell, heading, or paragraph) containing `pos`."""
    n = len(text)
    ls = text.rfind("\n", 0, pos) + 1
    nl = text.find("\n", pos)
    le = nl if nl != -1 else n
    ln = bisect.bisect_right(line_starts, pos) - 1 if line_starts else -1
    if ln in table_lines:
        p = pos
        while p < le:
            if text[p] == "\\" and p + 1 < le:
                p += 2
                continue
            if text[p] == "|":
                return p
            p += 1
        return le
    if ln in raw_html_lines:
        while nl != -1 and (ln + 1) in raw_html_lines:
            ln += 1
            nl = text.find("\n", nl + 1)
        return nl if nl != -1 else n
    if ATX_HEADING.match(text[ls:le].rstrip("\r")):
        return le
    while nl != -1:
        ln += 1
        next_nl = text.find("\n", nl + 1)
        end = next_nl if next_nl != -1 else n
        if ln in table_lines or ln in raw_html_lines or BLOCK_START.match(text[nl + 1 : end].rstrip("\r")):
            return nl
        nl = next_nl
    return n


def _unclosed_html_comment(line: str) -> int:
    """Return index of an unclosed HTML comment opener on `line` (outside escapes/inline code), or -1."""
    i, n = 0, len(line)
    while i < n:
        if line[i] == "\\" and i + 1 < n and line[i + 1] in ASCII_PUNCT:
            i += 2
        elif line[i] == "`":
            i, _ = _close_code_span(line, i, n)
        elif line.startswith("<!--", i):
            if (end := line.find("-->", i + 4)) == -1:
                return i
            i = end + 3
        else:
            i += 1
    return -1


def _open_fence(s: str) -> tuple[str, int] | None:
    """Return `(char, length)` if `s` opens a CommonMark fenced code block within 3 leading spaces, else None."""
    m = BARE_FENCE.match(s)
    if not m or (m.group(2)[0] == "`" and "`" in s[m.end() :]):
        return None
    return m.group(2)[0], len(m.group(2))


class _BlockState:
    """Incremental CommonMark/GFM block container state shared across top-level and arbitrarily nested blockquotes."""

    def __init__(self) -> None:
        self.list_cols: list[int] = []
        self.empty_list = False
        self.can_indent = True
        self.in_para = False
        self.prev_pipe = False
        self.in_table = False
        self.fence: tuple[str, int, int, int] | None = None
        self.html_closer: re.Pattern | str | None = None
        self.html_col = 0
        self.child_quote: _BlockState | None = None

    def ends_in_para(self) -> bool:
        """Return True if the innermost open block currently ends in a paragraph (allowing lazy continuation)."""
        return self.child_quote.ends_in_para() if self.child_quote is not None else self.in_para

    def step(
        self,
        line: str,
        k: int = 0,
        lines: list[str] | None = None,
        table_lines: set[int] | None = None,
        raw_html_lines: set[int] | None = None,
        depth: int = 0,
    ) -> None:
        """Advance block state by one line, masking non-visible block lines in `lines` when provided."""
        raw = line.rstrip("\r")
        expanded = raw.expandtabs(4)
        non_blank = bool(expanded.strip())
        lead = len(expanded) - len(expanded.lstrip(" ")) if non_blank else 0

        if self.fence is not None:
            char, length, close_max, container_col = self.fence
            if container_col and non_blank and lead < container_col:
                self.fence = None
                self.can_indent = True
            else:
                if lines is not None:
                    lines[k] = " " * len(line)
                if is_fence_close(expanded, char, length, close_max):
                    self.fence = None
                    self.can_indent = True
                self.in_para = self.prev_pipe = self.in_table = self.empty_list = False
                return

        if self.html_closer is not None:
            if (self.html_closer == "" and not non_blank) or (self.html_col and non_blank and lead < self.html_col):
                self.html_closer = None
                self.can_indent = True
            elif self.html_closer == "":
                if raw_html_lines is not None:
                    raw_html_lines.add(k)
                self.in_para = self.prev_pipe = self.in_table = False
                return
            elif self.html_closer == "<!--":
                self.in_para = self.prev_pipe = self.in_table = False
                if (pos := line.find("-->")) == -1:
                    if lines is not None:
                        lines[k] = " " * len(line)
                    return
                rest = line[pos + 3 :]
                if (reopen := _unclosed_html_comment(rest)) != -1:
                    if lines is not None:
                        lines[k] = " " * (pos + 3) + rest[:reopen] + " " * (len(rest) - reopen)
                    return
                if lines is not None:
                    lines[k] = " " * (pos + 3) + rest
                self.html_closer = None
                self.can_indent = True
                return
            else:
                self.in_para = self.prev_pipe = self.in_table = False
                if (pos := _html_block_close_end(line, self.html_closer)) != -1:
                    if lines is not None:
                        lines[k] = " " * pos + line[pos:]
                        if lines[k].strip() and raw_html_lines is not None:
                            raw_html_lines.add(k)
                    self.html_closer = None
                    self.can_indent = True
                elif lines is not None:
                    lines[k] = " " * len(line)
                return

        if not non_blank:
            if self.empty_list and self.list_cols:
                self.list_cols.pop()
            self.child_quote = None
            self.can_indent, self.in_para, self.prev_pipe, self.in_table, self.empty_list = (
                True,
                False,
                False,
                False,
                False,
            )
            return

        base = self.list_cols[-1] if self.list_cols else 0
        if self.child_quote is not None and not (lead <= base + 3 and expanded.lstrip(" ").startswith(">")):
            rel = expanded[base:] if lead >= base else expanded
            if (
                self.child_quote.ends_in_para()
                and not QUOTE_BREAK.match(rel)
                and _html_block_closer(rel) is None
                and _open_fence(rel) is None
                and _list_content_col(expanded, base) is None
            ):
                if lines is not None:
                    lines[k] = " " * len(line)
                self.can_indent = self.in_table = self.prev_pipe = False
                return
            self.child_quote = None

        popped = False
        while self.list_cols and lead < self.list_cols[-1]:
            self.list_cols.pop()
            self.empty_list = False
            popped = True
        if popped:
            self.child_quote = None
            self.prev_pipe = False
        base = self.list_cols[-1] if self.list_cols else 0

        if self.can_indent and lead >= base + 4:
            if lines is not None:
                lines[k] = " " * len(line)
            self.child_quote = None
            self.in_para = self.prev_pipe = self.in_table = self.empty_list = False
            return

        prev_can_indent, prev_in_para, prev_pipe = self.can_indent, self.in_para, self.prev_pipe
        self.can_indent = self.in_para = self.prev_pipe = False

        if not prev_can_indent and lead <= base + 3 and SETEXT_UNDERLINE.match(expanded[base:]):
            self.child_quote = None
            self.can_indent, self.in_table, self.empty_list = True, False, False
            return

        off = _consume_list_markers(expanded, self.list_cols, allow_empty=prev_can_indent)
        if off:
            self.child_quote = None
            self.in_table = False
        content = expanded[off:]
        content_lead = len(content) - len(content.lstrip(" ")) - (0 if off else base)
        if off and not content.strip():
            self.can_indent, self.empty_list = True, True
            return
        self.empty_list = False
        if off and content_lead >= 4:
            if lines is not None:
                lines[k] = " " * len(line)
            self.can_indent = True
            return

        rel_content = content[base:] if not off else content
        if content_lead <= 3 and rel_content.lstrip(" ").startswith(">"):
            if lines is not None:
                lines[k] = " " * len(line)
            self.can_indent, self.in_table = True, False
            inner = SINGLE_QUOTE.sub("", rel_content, count=1)
            if self.child_quote is None:
                self.child_quote = _BlockState()
            if depth < 50:
                self.child_quote.step(inner, depth=depth + 1)
            else:
                self.child_quote.in_para = bool(inner.strip())
            return

        if (
            content_lead <= 3
            and (closer := _html_block_closer(rel_content, allow_type7=prev_can_indent or bool(off))) is not None
        ):
            self.in_table = False
            container_col = self.list_cols[-1] if self.list_cols else 0
            if closer == "":
                if raw_html_lines is not None:
                    raw_html_lines.add(k)
                self.html_closer, self.html_col = "", container_col
            elif closer == "<!--":
                html_start = line.find("<!--")
                if (open_idx := _unclosed_html_comment(line[html_start:])) != -1:
                    if lines is not None:
                        lines[k] = line[: html_start + open_idx] + " " * (len(line) - html_start - open_idx)
                    self.html_closer, self.html_col = "<!--", container_col
                else:
                    self.can_indent = True
            elif (pos := _html_block_close_end(line, closer)) != -1:
                if lines is not None:
                    lines[k] = " " * pos + line[pos:]
                    if lines[k].strip() and raw_html_lines is not None:
                        raw_html_lines.add(k)
                self.can_indent = True
            else:
                if lines is not None:
                    lines[k] = " " * len(line)
                self.html_closer, self.html_col = closer, container_col
            return

        if content_lead <= 3 and (opened := _open_fence(rel_content)) is not None:
            if lines is not None:
                lines[k] = " " * len(line)
            container_col = self.list_cols[-1] if self.list_cols else 0
            self.fence = (opened[0], opened[1], container_col + 3, container_col)
            self.in_table = False
            return

        if prev_can_indent and content_lead <= 3 and LINK_REF_DEF.match(rel_content):
            if lines is not None:
                lines[k] = " " * len(line)
            self.can_indent, self.in_table = True, False
            return

        if content_lead <= 3 and (ATX_HEADING.match(rel_content) or THEMATIC_BREAK.match(rel_content)):
            self.can_indent, self.in_table = True, False
            return

        if prev_in_para and prev_pipe and not off and _is_table_delim(rel_content):
            if table_lines is not None:
                table_lines.add(k - 1)
                table_lines.add(k)
            self.in_table, self.can_indent = True, True
            return

        if self.in_table:
            if table_lines is not None:
                table_lines.add(k)
            self.can_indent = True
            return

        self.in_para = True
        self.prev_pipe = "|" in rel_content


def mask_markdown(text: str, *, inline_code: bool = True) -> str:
    """Replace Markdown fenced blocks, blockquotes, HTML comments/raw blocks, and optional inline code with spaces."""
    if not text:
        return ""
    lines = text.split("\n")
    state, table_lines, raw_html_lines = _BlockState(), set(), set()
    for k in range(len(lines)):
        state.step(lines[k], k, lines, table_lines, raw_html_lines)
    joined = "\n".join(lines)
    line_starts: list[int] = []
    if table_lines or raw_html_lines:
        pos = 0
        for line in lines:
            line_starts.append(pos)
            pos += len(line) + 1
    chars, i, n, block_limit = list(joined), 0, len(joined), -1

    def _blank(start: int, stop: int) -> None:
        for p in range(start, stop):
            if chars[p] != "\n":
                chars[p] = " "

    def _in_raw_html(pos: int) -> bool:
        return bool(raw_html_lines) and (bisect.bisect_right(line_starts, pos) - 1) in raw_html_lines

    while i < n:
        if chars[i] == "\\" and i + 1 < n and chars[i + 1] in ASCII_PUNCT:
            i += 2  # CommonMark backslash escape never starts a code span or HTML comment
            continue
        if chars[i] == "`":
            if _in_raw_html(i):
                nl = joined.find("\n", i)
                span_limit = nl if nl != -1 else n
            else:
                if i >= block_limit:
                    block_limit = _inline_block_end(joined, i, line_starts, table_lines, raw_html_lines)
                span_limit = block_limit
            nxt, matched_end = _close_code_span(joined, i, span_limit)
            if matched_end and (inline_code or "\n" in joined[i:matched_end]):
                _blank(i, matched_end)
            i = nxt
            continue
        if joined.startswith("<!--", i):
            if i >= block_limit:
                block_limit = _inline_block_end(joined, i, line_starts, table_lines, raw_html_lines)
            in_raw = _in_raw_html(i)
            if (end := joined.find("-->", i + 4, n if in_raw else block_limit)) != -1:
                _blank(i, end + 3)
                i = end + 3
            elif in_raw:
                _blank(i, n)
                i = n
            else:
                i += 4
            continue
        if chars[i] == "<":
            if i >= block_limit:
                block_limit = _inline_block_end(joined, i, line_starts, table_lines, raw_html_lines)
            tag_end, open_tag = _html_tag_end(joined, i, block_limit)
            if tag_end:
                if open_tag in HTML_MASKED_CLOSE:
                    container_limit = (
                        n if open_tag in HTML_RAW_TAGS or open_tag in HTML_BLOCK_MASK_TAGS else block_limit
                    )
                    end = _html_container_end(joined, tag_end, open_tag, container_limit)
                    _blank(i, end)
                    i = end
                    continue
                if inline_code:  # preserve HTML tags when inline_code=False so markup like <del> never creates a match
                    _blank(i, tag_end)
                i = tag_end
                continue
        if chars[i] == "]":
            if _in_raw_html(i):
                i += 1
                continue
            if i >= block_limit:
                block_limit = _inline_block_end(joined, i, line_starts, table_lines, raw_html_lines)
            if m := INLINE_LINK_DEST.match(joined, i, block_limit):
                if inline_code:
                    _blank(i + 1, m.end())
                i = m.end()
                continue
        i += 1
    return "".join(chars)


def remove_html_comments(body: str) -> str:
    """Removes HTML comments from a string using regex pattern matching."""
    return re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip() if body else ""


def should_skip_file(path: str) -> bool:
    """Return True if file path matches a generated/minified skip pattern (lock files, images, etc.)."""
    normalized = Path(path).as_posix()
    normalized = normalized[2:] if normalized.startswith("./") else normalized
    filename = normalized.rsplit("/", 1)[-1]
    return any(pattern.search(candidate) for pattern in SKIP_PATTERNS for candidate in (normalized, filename))


def parse_diff_path(line: str) -> str | None:
    """Extract the destination path from a `diff --git` header, unquoting Git escapes and handling ` b/`."""
    if not line.startswith("diff --git "):
        return None
    rest = line[11:]
    if rest.endswith('"') and (idx := rest.rfind(' "b/')) != -1:
        raw = re.sub(
            rb"\\([0-7]{3}|.)",
            lambda m: bytes([int(m[1], 8)]) if len(m[1]) == 3 else _GIT_UNESCAPE.get(m[1], m[1]),
            rest[idx + 4 : -1].encode(),
        )
        return raw.decode("utf-8", errors="replace")
    mid = (len(rest) - 1) // 2
    if rest.startswith("a/") and len(rest) % 2 == 1 and rest[mid : mid + 3] == " b/" and rest[2:mid] == rest[mid + 3 :]:
        return rest[mid + 3 :]
    return match.group(1).rstrip('"') if (match := DIFF_FILE_PATTERN.search(line)) else None


def is_added_diff_header(lines) -> bool:
    """Return True if a diff chunk's header lines indicate a newly added or copied blob (not a submodule)."""
    added = False
    for line in lines:
        if line.startswith(("--- ", "+++ ", "@@ ", "Binary files ")):
            break
        if line.startswith(("new file mode 160000", "new mode 160000")):
            return False
        if line.startswith(("new file mode", "copy to ")):
            added = True
    return added


def filter_diff_text(diff_text: str, return_added: bool = False):
    """Filter diff text to exclude lock files and other generated files, returning (filtered_diff, skipped_files)."""
    if not diff_text or diff_text.startswith("ERROR"):
        return (diff_text, [], []) if return_added else (diff_text, [])
    filtered_lines, skipped_files, added_skipped = [], set(), set()
    current, skip_current, skipped_chunk = None, False, []

    def flush_skipped():
        if skip_current and current and is_added_diff_header(skipped_chunk):
            added_skipped.add(current)

    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            flush_skipped()
            current = parse_diff_path(line)
            skip_current = bool(current and should_skip_file(current))
            skipped_chunk = []
            if skip_current:
                skipped_files.add(current)
            else:
                filtered_lines.append(line)
        elif not skip_current:
            filtered_lines.append(line)
        elif len(skipped_chunk) < 10:  # diff headers precede ---/Binary/@@ within a few lines
            skipped_chunk.append(line)
    flush_skipped()
    result = ("\n".join(filtered_lines), sorted(skipped_files))
    return (*result, sorted(added_skipped)) if return_added else result


def format_skipped_files_dropdown(skipped_files: list[str], max_files: int = 100) -> str:
    """Format skipped files as a collapsible HTML details dropdown for GitHub Markdown."""
    if not skipped_files:
        return ""
    count = len(skipped_files)
    summary = f"📋 Skipped {count} file{'s' if count != 1 else ''} (lock files, generated, images, etc.)"
    file_list = "\n".join(f"- `{f}`" for f in sorted(skipped_files)[:max_files])
    if count > max_files:
        file_list += f"\n- ... and {count - max_files} more"
    return f"\n<details><summary>{summary}</summary>\n\n{file_list}\n</details>\n"


def format_skipped_files_note(skipped_files: list[str], max_files: int = 10) -> str:
    """Format skipped files as a brief inline note for AI prompts."""
    if not skipped_files:
        return ""
    note = "\n\nNote: The following auto-generated/lock files were also modified but diff details omitted: "
    note += ", ".join(f"`{f}`" for f in skipped_files[:max_files])
    if len(skipped_files) > max_files:
        note += f" and {len(skipped_files) - max_files} more"
    return note


def clean_url(url):
    """Remove extra characters from URL strings."""
    url = str(url).replace(".git@main", "").replace("git+", "")
    for _ in range(2):  # two passes handle nested quotes and trailing punctuation
        url = url.strip("\"'").rstrip(".,:;!?`\\")
    return url


def allow_redirect(start="", end=""):
    """Check if a redirect target should be applied based on simple allow rules."""
    start_lower = start.lower()
    end_lower = end.lower()
    return (
        end
        and end.startswith("https://")
        and not start_lower.endswith(".git")  # git clone URLs, i.e. https://github.com/org/repo.git
        and all(item not in end_lower for item in REDIRECT_END_IGNORE_LIST)
        and all(item not in start_lower for item in REDIRECT_START_IGNORE_LIST)
        and not any(p.search(end) and not (added and p.search(start)) for p, added in REDIRECT_END_REJECT_PATTERNS)
    )


def same_site(url1, url2):
    """Return True when two URLs share a host, ignoring a leading www."""
    hosts = {(parse.urlsplit(u).hostname or "").lower() for u in (url1, url2)}
    return len({h[4:] if h.startswith("www.") else h for h in hosts}) == 1


def brave_search(query, api_key, count=5):
    """Search for alternative URLs using Brave Search API."""
    if not api_key:
        return
    if len(query) > 400:
        print(f"WARNING ⚠️ Brave search query length {len(query)} exceed limit of 400 characters, truncating.")
    url = f"https://api.search.brave.com/res/v1/web/search?q={parse.quote(query.strip()[:400])}&count={count}"
    try:
        response = requests.get(
            url, headers={"X-Subscription-Token": api_key, "Accept": "application/json"}, timeout=10
        )
        data = response.json() if response.status_code == 200 else {}
    except Exception as e:  # a search outage must never block the caller from returning its text
        print(f"WARNING ⚠️ Brave search failed: {e}")
        return []
    results = data.get("web", {}).get("results", []) if data else []
    return [result.get("url") for result in results if result.get("url")]


LIVE_URLS = {}  # url -> (True, final URL), so each live link is checked once per process


def resolves(host):
    """Return True if DNS resolves host, to tell a missing host from a resolver that is down."""
    try:
        socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    return True


def is_url(url, session=None, check=True, max_attempts=3, timeout=3, return_url=False, redirect=False):
    """Check if a URL exists: True if live, False if dead (404, 410, unknown host), None if inconclusive."""
    try:
        # Check allow list
        if any(x in url for x in tuple(URL_IGNORE_LIST)):  # snapshot: other threads add to it
            return (True, url) if return_url else True

        # Check structure
        result = parse.urlparse(url)
        partition = result.netloc.partition(".")  # i.e. netloc = "github.com" -> ("github", ".", "com")
        if not result.scheme or not partition[0] or not partition[2] or (url in URL_ERROR_LIST):
            return (False, url) if return_url else False

        if check:
            requester = session or requests
            kwargs = {"timeout": timeout, "allow_redirects": True}
            if not session:
                kwargs["headers"] = REQUESTS_HEADERS

            for attempt in range(max_attempts):
                for method in ("head", "get"):  # GET also covers servers that refuse, reset or hang on HEAD
                    try:
                        response = getattr(requester, method)(url, stream=method == "get", **kwargs)
                    except requests.exceptions.ConnectTimeout:
                        break  # an unreachable host fails GET the same way
                    except ValueError:  # requests' InvalidURL and InvalidSchema: a malformed URL
                        return (False, url) if return_url else False
                    except Exception:
                        continue
                    response.close()
                    # Only update URL if there were actual HTTP redirects (indicated by response.history)
                    if redirect and response.history and allow_redirect(start=url, end=response.url):
                        end = parse.urlsplit(response.url)  # Ultralytics URLs drop the trailing slash their hosts add
                        ultralytics = end.hostname == "ultralytics.com" or (end.hostname or "").endswith(
                            ".ultralytics.com"
                        )
                        url = parse.urlunsplit(end._replace(path=end.path.rstrip("/"))) if ultralytics else response.url
                    if response.status_code not in BAD_HTTP_CODES:
                        return (True, url) if return_url else True
                    if method == "head":
                        continue

                    # If GitHub and check fails (repo might be private), add the base GitHub URL to ignore list
                    if result.hostname == "github.com":
                        parts = result.path.strip("/").split("/")
                        if len(parts) >= 2:
                            base_url = f"https://github.com/{parts[0]}/{parts[1]}"  # https://github.com/org/repo
                            try:
                                private = requester.head(base_url, **kwargs).status_code == 404
                            except Exception:
                                return (None, url) if return_url else None
                            if private:
                                URL_IGNORE_LIST.add(base_url)
                                return (True, url) if return_url else True
                    if response.status_code >= 500 and attempt < max_attempts - 1:
                        break  # a server error may be transient (e.g. GitHub throttling with 504), so retry
                    valid = False if response.status_code in DEAD_HTTP_CODES else None
                    return (valid, url) if return_url else valid
                if attempt < max_attempts - 1:
                    time.sleep(2**attempt)  # both requests failed transiently, so retry with exponential backoff
            if not requests.utils.get_environ_proxies(url):  # every attempt failed; behind a proxy, DNS says nothing
                try:
                    socket.getaddrinfo(result.hostname, None)
                except socket.gaierror as e:
                    # macOS also reports a DNS outage as EAI_NONAME, so confirm the resolver still works
                    if e.errno == socket.EAI_NONAME and resolves("example.com"):
                        return (False, url) if return_url else False  # the host does not exist
            return (None, url) if return_url else None
        return (True, url) if return_url else True
    except Exception:
        return (False, url) if return_url else False


def check_links_in_string(text, verbose=True, return_bad=False, replace=False):
    """Process text, find URLs outside code, check for 404s, and handle replacements with redirects or Brave search."""
    code = [m.span() for m in CODE_PATTERN.finditer(text)]  # code URLs are often partial, so code is left alone

    def in_code(match, group):
        """Return True when a URL match starts inside a code span."""
        return any(start <= match.start(group) < end for start, end in code)

    urls = []
    for match in URL_PATTERN.finditer(text):
        group = "md_url" if match["md_url"] else "plain_url"
        url = match[group]
        if url and parse.urlparse(url).scheme in {"http", "https"} and not in_code(match, group):
            urls.append((match["md_text"] or "", clean_url(url)))

    with requests.Session() as session, ThreadPoolExecutor(max_workers=64) as executor:
        session.headers.update(REQUESTS_HEADERS)
        session.cookies = requests.cookies.RequestsCookieJar()
        unique = [u for u in dict.fromkeys(url for _, url in urls) if u not in LIVE_URLS]  # check each URL once
        checked = dict(zip(unique, executor.map(lambda u: is_url(u, session, return_url=True, redirect=True), unique)))
        LIVE_URLS.update({u: r for u, r in checked.items() if r[0] is True})
        results = [checked.get(url) or LIVE_URLS[url] for _, url in urls]
        bad_urls = [url for (title, url), (valid, redirect) in zip(urls, results) if not valid]

        if replace:
            replacements, searched = {}, set()

            # Process all URLs for replacements
            brave_api_key = os.getenv("BRAVE_API_KEY")
            for (title, url), (valid, redirect) in zip(urls, results):
                # Handle invalid URLs with Brave search. Two queries, not two attempts: the dead URL biases the
                # first toward the site root, so the second drops it and searches the link text on its domain.
                if valid is False:  # an inconclusive check (None) keeps its link
                    if url in searched:  # search once per URL, however many times it occurs
                        continue
                    searched.add(url)
                    for query in (
                        f"{(redirect or url)[:200]} {title[:199]}",
                        f"{title[:199]} {parse.urlparse(url).netloc}",
                    ):
                        search_urls = brave_search(query, brave_api_key, count=3) or []
                        candidates = (  # a page that moved within its site (or the site it redirects to)
                            u
                            for u in search_urls
                            if u != url
                            and parse.urlsplit(u).path.strip("/")
                            and any(same_site(u, s) for s in (url, redirect))
                        )
                        if best_url := next((u for u in candidates if is_url(u, session)), None):
                            replacements[url] = best_url
                            break
                # Handle redirects for valid URLs
                elif valid and redirect and redirect != url:
                    replacements[url] = redirect

            if verbose and replacements:
                print(
                    f"WARNING ⚠️ replaced {len(replacements)} links:\n"
                    + "\n".join(f"  {k}: {v}" for k, v in replacements.items())
                )

            def replace_link(match):
                """Swap a matched URL for its replacement, or unlink a dead Markdown link that nothing could fix."""
                group = "md_url" if match["md_url"] else "plain_url"
                raw_url = match[group]
                if in_code(match, group):
                    return match[0]
                if not (new_url := replacements.get(clean_url(raw_url))):
                    image = match.string[match.start() - 1 : match.start()] == "!" or match[0].startswith("[!")
                    return (
                        match["md_text"] if group == "md_url" and not image and clean_url(raw_url) in dead else match[0]
                    )
                start, end = (i - match.start() for i in match.span(group))
                suffix = raw_url[len(raw_url.rstrip(".,:;!?`\\")) :]  # trailing punctuation clean_url() dropped
                return f"{match[0][:start]}{new_url}{suffix}{match[0][end:]}"

            dead = {u for (_, u), (valid, _) in zip(urls, results) if valid is False} - set(replacements)
            text = URL_PATTERN.sub(replace_link, text)
            bad_urls = [url for url in bad_urls if url not in replacements]  # unfixable links stay reported

    passing = not bad_urls
    if verbose and not passing:
        print(f"WARNING ⚠️ errors found in URLs {bad_urls}")

    if replace:
        return (passing, bad_urls, text) if return_bad else text
    return (passing, bad_urls) if return_bad else passing
