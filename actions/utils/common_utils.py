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
FENCE_CLOSE = re.compile(r"^( *)(`{3,}|~{3,})[ \t\r]*$")
LIST_MARKER = re.compile(r"([ ]*)([-*+]|\d{1,9}[.)])([ ]+|$)")
SINGLE_QUOTE = re.compile(r"^ {0,3}> ?")
BARE_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})")
INDENTED_FENCE = re.compile(r"^( *)(`{3,}|~{3,})")
QUOTE_BREAK = re.compile(
    r"^(?:[ \t]*$| {0,3}(?:>|#{1,6}(?:[ \t]|$)|(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$|(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)))"
)
SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
THEMATIC_BREAK = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
HTML_RAW_OPEN = re.compile(r"^ {0,3}<(pre|script|style|textarea)(?:[ \t/>]|$)", re.IGNORECASE)
HTML_RAW_TAGS = frozenset({"script", "style", "textarea"})
HTML_BLOCK_MASK_TAGS = frozenset({"blockquote", "pre"})
HTML_BLOCK_OPEN = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t/>]|$)",
    re.IGNORECASE,
)
HTML_TAG_NAME = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9-]*)(?=[ \t\r\n/>])")
HTML_MD_ATTR = re.compile(
    r"""(?:^|\s)markdown(?:\s*=\s*(?:"(?:1|block|span)"|'(?:1|block|span)'|1|block|span))?(?=[\s/>]|$)""",
    re.IGNORECASE,
)
HTML_MASKED_CLOSE = {
    tag: re.compile(rf"</{tag}[ \t\r\n]*>", re.IGNORECASE)
    for tag in ("pre", "code", "blockquote", "del", "script", "style", "textarea")
}
AUTOLINK = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>")
GFM_AUTOLINK_SCHEME = re.compile(r"(?:https?|ftp)://", re.IGNORECASE)
ATX_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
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


def _thematic_break_floor(raw: str, end_pos: int) -> tuple[int, str]:
    """Return `(floor, char)` where `raw[floor:end_pos]` has only `char` in `-*_` and spaces, else `(end_pos + 1, "")`."""
    if not end_pos or raw[end_pos - 1] not in {"-", "*", "_"}:
        return end_pos + 1, ""
    ch, p = raw[end_pos - 1], end_pos - 1
    while p > 0 and raw[p - 1] in {ch, " ", "\t"}:
        p -= 1
    return p, ch


def _list_content_col(
    raw: str,
    base: int,
    *,
    off: int = 0,
    end_pos: int | None = None,
    tb_floor: int | None = None,
    tb_ch: str = "",
    allow_empty: bool = True,
) -> int | None:
    """Return the CommonMark content column if `raw[off:]` opens a list item within 3 spaces of `base`, else None."""
    if end_pos is None:
        end_pos = len(raw.rstrip(" \t"))
    if tb_floor is None:
        tb_floor, tb_ch = _thematic_break_floor(raw, end_pos)
    if not (m := LIST_MARKER.match(raw, off)) or len(m.group(1)) > base + 3:
        return None
    if off >= tb_floor and raw.count(tb_ch, off, end_pos) >= 3:
        return None
    if not allow_empty and (m.end() >= end_pos or (m.group(2)[0].isdigit() and int(m.group(2)[:-1]) != 1)):
        return None
    if not m.group(3):
        return m.end() - off + 1  # bare marker at EOL reserves 1 space for its CommonMark content column
    return m.end() - off - len(m.group(3)) + 1 if m.end() >= end_pos or len(m.group(3)) > 4 else m.end() - off


def _consume_list_markers(raw: str, list_cols: list[int], *, allow_empty: bool = True) -> int:
    """Push CommonMark list content columns for leading list markers on `raw`, returning content start index."""
    end_pos = len(raw.rstrip(" \t"))
    tb_floor, tb_ch = _thematic_break_floor(raw, end_pos)
    off = 0
    while (
        col := _list_content_col(
            raw,
            (list_cols[-1] if list_cols else 0) - off,
            off=off,
            end_pos=end_pos,
            tb_floor=tb_floor,
            tb_ch=tb_ch,
            allow_empty=allow_empty or off > 0,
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


def iter_markdown_fences(lines: list[str], max_indent: int | None = 3, raw_html_lines: set[int] | None = None):
    """Yield `(start, end, prefix, indent, marker, tag, close)` for each fenced block in `lines`."""
    fences: list = []
    state = _BlockState(max_indent=max_indent, fences=fences, md_in_html=True, raw_html_lines=raw_html_lines)
    for k, line in enumerate(lines):
        state.step(line, k)
    state.flush(len(lines) - 1)
    yield from fences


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


TABLE_DELIM_CELL = re.compile(r"^[ \t]*:?-+:?[ \t]*$")


def _table_row_cols(s: str) -> int:
    """Return the GFM table cell count for header row `s` (unescaped `|` delimiters, optional outer pipes)."""
    st = s.strip(" \t")
    if not st or st == "|":
        return 0
    pipes = [i for i, ch in enumerate(st) if ch == "|" and (i == 0 or st[i - 1] != "\\")]
    if not pipes:
        return 1
    lo = 1 if pipes[0] == 0 else 0
    hi = len(pipes) - 1 if len(pipes) > lo and pipes[-1] == len(st) - 1 else len(pipes)
    return hi - lo + 1


def _table_delim_cols(s: str) -> int:
    """Return the GFM table column count if `s` is a valid delimiter row (<=3 spaces indent), else 0."""
    if len(s) - len(s.lstrip(" ")) > 3:
        return 0
    st = s.strip(" \t")
    if ("|" not in st and ":" not in st) or "-" not in st or LIST_MARKER.match(s):
        return 0
    if st.startswith("|"):
        st = st[1:]
    if st.endswith("|"):
        st = st[:-1]
    cells = st.split("|")
    return len(cells) if cells and all(TABLE_DELIM_CELL.match(c) for c in cells) else 0


def _inline_link_dest_end(text: str, i: int, limit: int) -> int:
    """Given `text[i] == ']'`, return exclusive end index of a CommonMark `(...)` inline link destination/title, else 0."""
    if i + 1 >= limit or text[i + 1] != "(":
        return 0
    j = i + 2
    while j < limit and text[j] in " \t\r\n":
        j += 1
    if j >= limit:
        return 0
    if text[j] == ")":
        return j + 1
    if text[j] == "<":
        j += 1
        while j < limit and text[j] not in "<>\r\n":
            j += 2 if text[j] == "\\" and j + 1 < limit and text[j + 1] in ASCII_PUNCT else 1
        if j >= limit or text[j] != ">":
            return 0
        j += 1
    else:
        depth = 0
        while j < limit and text[j] not in " \t\r\n":
            ch = text[j]
            if ch == "\\" and j + 1 < limit and text[j + 1] in ASCII_PUNCT:
                j += 2
                continue
            if ch == "(":
                depth += 1
                if depth > 32:
                    return 0
            elif ch == ")":
                if depth == 0:
                    return j + 1
                depth -= 1
            j += 1
        if depth:
            return 0
    ws_start = j
    while j < limit and text[j] in " \t\r\n":
        j += 1
    if j >= limit:
        return 0
    if text[j] == ")":
        return j + 1
    if j == ws_start or (j := _link_title_end(text, j, limit)) == -1:
        return 0
    while j < limit and text[j] in " \t\r\n":
        j += 1
    return j + 1 if j < limit and text[j] == ")" else 0


def _gfm_autolink_end(text: str, i: int, limit: int, *, in_table: bool = False) -> int:
    """Return exclusive end index of a GFM extended autolink (`http(s)://`, `ftp://`, `www.`) at `i`, else 0."""
    if text.startswith("www.", i, limit):
        if (
            i > 0
            and text[i - 1] not in " \t\r\n(*_~"
            and not (in_table and text[i - 1] == "|" and (i < 2 or text[i - 2] != "\\"))
        ):
            return 0
        dom_start = i
    elif (m := GFM_AUTOLINK_SCHEME.match(text, i, limit)) and (
        i == 0 or not (text[i - 1].isascii() and text[i - 1].isalpha())
    ):
        dom_start = m.end()
        if dom_start >= limit or not text[dom_start].isalnum():
            return 0
    else:
        return 0
    p = dom_start
    while p < limit and text[p].isascii() and (text[p].isalnum() or text[p] in "-_."):
        p += 1
    if any("_" in seg for seg in text[dom_start:p].split(".")[-2:]):
        return 0
    end = p
    while end < limit and text[end] not in " \t\r\n<":
        end += 1
    opens = closes = -1
    while end > i:
        ch = text[end - 1]
        if ch in "?!.,:*_~'\"":
            end -= 1
        elif ch == ")":
            if opens == -1:
                opens, closes = text.count("(", i, end), text.count(")", i, end)
            if opens >= closes:
                break
            closes -= 1
            end -= 1
        elif ch == ";":
            k = end - 2
            while k >= i and text[k].isascii() and text[k].isalpha():
                k -= 1
            end = k if k >= i and k < end - 2 and text[k] == "&" else end - 1
        else:
            break
    return end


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
            open_name = "" if m.group(1) or text[i:j].rstrip(" \t\r\n").endswith("/") else m.group(2).lower()
            return j + 1, open_name
        elif ch == "<":
            return 0, ""
        j += 1
    return 0, ""


def _inline_block_end(
    text: str,
    pos: int,
    line_starts: list[int],
    table_lines: set[int],
    raw_html_lines: set[int],
    para_cont_lines: set[int],
) -> int:
    """Return exclusive end index of the CommonMark inline block (table cell, heading, or paragraph) containing `pos`."""
    n = len(text)
    nl = text.find("\n", pos)
    le = nl if nl != -1 else n
    ln = bisect.bisect_right(line_starts, pos) - 1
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
    cont = raw_html_lines if ln in raw_html_lines else para_cont_lines
    while nl != -1 and (ln + 1) in cont:
        ln += 1
        nl = text.find("\n", nl + 1)
    return nl if nl != -1 else n


def _html_comment_end(text: str, i: int, limit: int) -> int:
    """Given `text.startswith('<!--', i)`, return exclusive end index of the comment before `limit`, or -1."""
    if text.startswith("<!-->", i, limit):
        return i + 5
    if text.startswith("<!--->", i, limit):
        return i + 6
    end = text.find("-->", i + 4, limit)
    return end + 3 if end != -1 else -1


def _unclosed_html_comment(line: str) -> int:
    """Return index of an unclosed HTML comment opener on `line` (outside escapes/inline code), or -1."""
    i, n = 0, len(line)
    while i < n:
        if line[i] == "\\" and i + 1 < n and line[i + 1] in ASCII_PUNCT:
            i += 2
        elif line[i] == "`":
            i, _ = _close_code_span(line, i, n)
        elif line.startswith("<!--", i):
            if (end := _html_comment_end(line, i, n)) == -1:
                return i
            i = end
        else:
            i += 1
    return -1


def open_fence(s: str, *, allow_indented: bool = False) -> tuple[str, str, str] | None:
    """Return `(indent, marker, tag)` if `s` opens a fenced code block, else None."""
    m = (INDENTED_FENCE if allow_indented else BARE_FENCE).match(s)
    if not m or (m.group(2)[0] == "`" and "`" in s[m.end() :]):
        return None
    return m.group(1), m.group(2), s[m.end() :].strip(" \t\r")


def _skip_ws(s: str, i: int, n: int) -> int:
    """Advance `i` past ASCII spaces and tabs in `s[:n]`."""
    while i < n and s[i] in " \t":
        i += 1
    return i


def _link_title_end(s: str, i: int, n: int) -> int:
    """Return exclusive end index of a CommonMark quoted/parenthesized link title at `i`, else -1."""
    if i >= n or s[i] not in {'"', "'", "("}:
        return -1
    close = ")" if s[i] == "(" else s[i]
    j = i + 1
    while j < n:
        ch = s[j]
        if ch == "\\" and j + 1 < n and s[j + 1] in ASCII_PUNCT:
            j += 2
            continue
        if close == ")" and ch == "(":
            return -1
        if ch == close:
            return j + 1
        j += 1
    return -1


def _strip_link_ref_defs(para_lines: list[tuple[int, str]], lines: list[str] | None) -> list[tuple[int, str]]:
    """Mask leading CommonMark link reference definitions (including multiline labels/titles) in `para_lines`."""
    buf = "\n".join(text for _, text in para_lines)
    n, offsets, pos = len(buf), [], 0
    for _, text in para_lines:
        offsets.append(pos)
        pos += len(text) + 1
    row = 0
    while row < len(para_lines):
        i = _skip_ws(buf, offsets[row], n)
        if i >= n or buf[i] != "[":
            break
        j, has_non_ws = i + 1, False
        while j < n:
            ch = buf[j]
            if ch == "\\" and j + 1 < n and buf[j + 1] in ASCII_PUNCT:
                has_non_ws = True
                j += 2
                continue
            if ch in "[]":
                break
            if ch not in " \t\r\n":
                has_non_ws = True
            j += 1
        if j + 1 >= n or buf[j] != "]" or buf[j + 1] != ":" or not has_non_ws:
            break
        j = _skip_ws(buf, j + 2, n)
        if j < n and buf[j] == "\n":
            j = _skip_ws(buf, j + 1, n)
        if j >= n or buf[j] == "\n":
            break
        if buf[j] == "<":
            j += 1
            while j < n and buf[j] not in "<>\r\n":
                j += 2 if buf[j] == "\\" and j + 1 < n and buf[j + 1] in ASCII_PUNCT else 1
            if j >= n or buf[j] != ">":
                break
            j += 1
        else:
            dest_start, depth = j, 0
            while j < n and buf[j] not in " \t\r\n":
                ch = buf[j]
                if ch == "\\" and j + 1 < n and buf[j + 1] in ASCII_PUNCT:
                    j += 2
                    continue
                if ch == "(":
                    depth += 1
                    if depth > 32:
                        depth = -1
                        break
                elif ch == ")":
                    if depth == 0:
                        depth = -1
                        break
                    depth -= 1
                j += 1
            if j == dest_start or depth < 0:
                break
        after_dest = j
        j = _skip_ws(buf, j, n)
        if j == n:
            commit = j
        elif buf[j] == "\n":
            dest_only_end = j
            t = _link_title_end(buf, _skip_ws(buf, j + 1, n), n)
            t_end = _skip_ws(buf, t, n) if t != -1 else -1
            commit = t_end if t_end != -1 and (t_end == n or buf[t_end] == "\n") else dest_only_end
        elif j > after_dest:
            t = _link_title_end(buf, j, n)
            t_end = _skip_ws(buf, t, n) if t != -1 else -1
            if t_end == -1 or (t_end < n and buf[t_end] != "\n"):
                break
            commit = t_end
        else:
            break
        consumed = buf.count("\n", offsets[row], commit) + 1
        if lines is not None:
            for idx, _ in para_lines[row : row + consumed]:
                lines[idx] = " " * len(lines[idx])
        row += consumed
    return para_lines[row:]


def _breaks_lazy(expanded: str, rel: str, base: int) -> bool:
    """Return True if `expanded` (with `rel` from `base`) starts a block that ends a lazy paragraph continuation."""
    return bool(
        QUOTE_BREAK.match(rel)
        or _html_block_closer(rel, allow_type7=True) is not None
        or open_fence(rel) is not None
        or _list_content_col(expanded, base) is not None
    )


class _BlockState:
    """Incremental CommonMark/GFM block container state shared across fence scanning, masking, and nested quotes."""

    def __init__(
        self,
        *,
        max_indent: int | None = 3,
        fences: list | None = None,
        md_in_html: bool = False,
        lines: list[str] | None = None,
        table_lines: set[int] | None = None,
        raw_html_lines: set[int] | None = None,
        para_cont_lines: set[int] | None = None,
    ) -> None:
        self.max_indent = max_indent
        self.fences = fences
        self.md_in_html = md_in_html
        self.lines = lines
        self.table_lines = table_lines
        self.raw_html_lines = raw_html_lines
        self.para_cont_lines = para_cont_lines
        self.list_cols: list[int] = []
        self.empty_list = False
        self.can_indent = True
        self.para_lines: list[tuple[int, str]] = []
        self.prev_table_cols = 0
        self.in_table = False
        self.fence: tuple[int, str, str, str, str, int, int] | None = None
        self.html_closer: re.Pattern | str | None = None
        self.html_col = 0
        self.md_html_tags: list[str] = []
        self.child_quote: _BlockState | None = None

    def ends_in_para(self) -> bool:
        """Return True if the innermost open block currently ends in a paragraph (allowing lazy continuation)."""
        return self.child_quote.ends_in_para() if self.child_quote is not None else bool(self.para_lines)

    def _flush_para(self, *, strip_refs: bool = True) -> None:
        """Strip leading link reference definitions from the active paragraph and record continuation lines."""
        if not self.para_lines:
            return
        rem = _strip_link_ref_defs(self.para_lines, self.lines) if strip_refs else self.para_lines
        if self.para_cont_lines is not None:
            for idx, _ in rem[1:]:
                self.para_cont_lines.add(idx)
        self.para_lines = []

    def flush(self, end: int) -> None:
        """Record any open fence, flush any open paragraph, and close nested blockquotes at `end`."""
        self._flush_para()
        if self.fence is not None:
            if self.fences is not None:
                start, prefix, indent, marker, tag, *_ = self.fence
                self.fences.append((start, end, prefix, indent, marker, tag, None))
            self.fence = None
        self._close_quote(end)

    def _close_quote(self, end: int) -> None:
        """Close any active child blockquote, flushing unclosed fences at `end`."""
        if self.child_quote is not None:
            self.child_quote.flush(end)
            self.child_quote = None

    def step(self, line: str, k: int = 0, depth: int = 0, prefix: str = "") -> None:
        """Advance block state by one line, masking non-visible lines in `self.lines` and recording fences."""
        lines, table_lines, raw_html_lines = self.lines, self.table_lines, self.raw_html_lines
        raw = line.rstrip("\r")
        expanded = raw.expandtabs(4)
        non_blank = bool(expanded.strip(" "))
        lead = len(expanded) - len(expanded.lstrip(" ")) if non_blank else 0

        if self.fence is not None:
            start, fprefix, findent, marker, tag, close_max, container_col = self.fence
            if container_col and non_blank and lead < container_col:
                if self.fences is not None:
                    self.fences.append((start, k - 1, fprefix, findent, marker, tag, None))
                self.fence = None
                self.can_indent = True
            else:
                if lines is not None:
                    lines[k] = " " * len(line)
                if close := is_fence_close(expanded, marker[0], len(marker), close_max):
                    if self.fences is not None:
                        self.fences.append((start, k, fprefix, findent, marker, tag, close))
                    self.fence = None
                    self.can_indent = True
                self.in_table = self.empty_list = False
                self.prev_table_cols = 0
                return

        if self.html_closer is not None:
            if (self.html_closer == "" and not non_blank) or (self.html_col and non_blank and lead < self.html_col):
                self.html_closer = None
                self.can_indent = True
            elif self.html_closer == "":
                if raw_html_lines is not None:
                    raw_html_lines.add(k)
                self.in_table = False
                self.prev_table_cols = 0
                return
            elif self.html_closer == "<!--":
                self.in_table = False
                self.prev_table_cols = 0
                if lines is None and raw_html_lines is not None:
                    raw_html_lines.add(k)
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
                self.in_table = False
                self.prev_table_cols = 0
                if lines is None and raw_html_lines is not None:
                    raw_html_lines.add(k)
                if (pos := _html_block_close_end(line, self.html_closer)) != -1:
                    if lines is not None:
                        lines[k] = " " * pos + line[pos:]
                        if lines[k].strip(" \t\r") and raw_html_lines is not None:
                            raw_html_lines.add(k)
                    self.html_closer = None
                    self.can_indent = True
                elif lines is not None:
                    lines[k] = " " * len(line)
                return

        if not non_blank:
            self._flush_para()
            if self.empty_list and self.list_cols:
                self.list_cols.pop()
            self._close_quote(k - 1)
            self.can_indent, self.prev_table_cols, self.in_table, self.empty_list = True, 0, False, False
            return

        base = self.list_cols[-1] if self.list_cols else 0
        if self.child_quote is not None and not (lead <= base + 3 and expanded.lstrip(" ").startswith(">")):
            rel = expanded[base:] if lead >= base else expanded
            if self.child_quote.ends_in_para() and not _breaks_lazy(expanded, rel, base):
                if lines is not None:
                    lines[k] = " " * len(line)
                self.can_indent = self.in_table = False
                self.prev_table_cols = 0
                return
            self._close_quote(k - 1)
            self.can_indent = True

        if self.list_cols and lead < self.list_cols[-1]:
            rem_base = next((col for col in reversed(self.list_cols) if col <= lead), 0)
            rel = expanded[rem_base:]
            if self.para_lines and not _breaks_lazy(expanded, rel, rem_base):
                self.para_lines.append((k, rel))
                self.prev_table_cols = _table_row_cols(rel)
                return
            self._flush_para()
            while self.list_cols and lead < self.list_cols[-1]:
                self.list_cols.pop()
            self.empty_list = False
            self._close_quote(k - 1)
            self.can_indent, self.prev_table_cols = True, 0
        base = self.list_cols[-1] if self.list_cols else 0

        if (
            self.can_indent
            and lead >= base + 4
            and (self.max_indent is not None or open_fence(expanded[base:], allow_indented=True) is None)
        ):
            if lines is not None:
                lines[k] = " " * len(line)
            self._close_quote(k - 1)
            self.in_table = self.empty_list = False
            self.prev_table_cols = 0
            return

        prev_can_indent, prev_in_para, prev_table_cols = self.can_indent, bool(self.para_lines), self.prev_table_cols
        self.can_indent, self.prev_table_cols = False, 0

        if prev_in_para and lead <= base + 3 and SETEXT_UNDERLINE.match(expanded[base:]):
            self._close_quote(k - 1)
            rem = _strip_link_ref_defs(self.para_lines, lines)
            if rem:
                if self.para_cont_lines is not None:
                    for idx, _ in rem[1:]:
                        self.para_cont_lines.add(idx)
                self.para_lines = []
                self.can_indent, self.in_table, self.empty_list = True, False, False
            else:
                self.para_lines = [(k, expanded[base:])]
                self.prev_table_cols = _table_row_cols(expanded[base:])
            return

        off = _consume_list_markers(expanded, self.list_cols, allow_empty=prev_can_indent)
        if off:
            self._flush_para()
            self._close_quote(k - 1)
            self.in_table = False
        content = expanded[off:]
        content_lead = len(content) - len(content.lstrip(" ")) - (0 if off else base)
        if off and not content.strip(" "):
            self.can_indent, self.empty_list = True, True
            return
        self.empty_list = False
        if (
            off
            and content_lead >= 4
            and (self.max_indent is not None or open_fence(content, allow_indented=True) is None)
        ):
            if lines is not None:
                lines[k] = " " * len(line)
            self.can_indent = True
            return

        rel_content = content[base:] if not off else content
        if content_lead <= 3 and rel_content.lstrip(" ").startswith(">"):
            self._flush_para()
            if lines is not None:
                lines[k] = " " * len(line)
            self.can_indent, self.in_table = True, False
            inner = SINGLE_QUOTE.sub("", rel_content, count=1)
            if self.child_quote is None:
                self.child_quote = _BlockState(
                    max_indent=self.max_indent,
                    fences=self.fences,
                    md_in_html=self.md_in_html,
                    raw_html_lines=raw_html_lines if lines is None else None,
                )
            if depth < 50:
                self.child_quote.step(inner, k=k, depth=depth + 1, prefix=f"{prefix}{expanded[:off]}> ")
            else:
                self.child_quote.para_lines = [(k, inner)] if inner.strip(" ") else []
            return

        if (
            content_lead <= 3
            and (closer := _html_block_closer(rel_content, allow_type7=prev_can_indent or bool(off))) is not None
        ):
            self._flush_para()
            self.in_table = False
            container_col = self.list_cols[-1] if self.list_cols else 0
            if closer == "":
                if raw_html_lines is not None:
                    raw_html_lines.add(k)
                if self.md_in_html:  # doc fence scanner: honor Python-Markdown md_in_html containers
                    tag_start = len(rel_content) - len(rel_content.lstrip(" "))
                    tag_end, open_tag = _html_tag_end(rel_content, tag_start, len(rel_content))
                    md_open = bool(open_tag and HTML_MD_ATTR.search(rel_content[tag_start:tag_end]))
                    if md_open or self.md_html_tags:
                        if md_open and f"</{open_tag}" not in rel_content[tag_end:].lower():
                            self.md_html_tags.append(open_tag)
                        elif (
                            self.md_html_tags
                            and (cm := HTML_TAG_NAME.match(rel_content, tag_start))
                            and cm.group(1)
                            and cm.group(2).lower() in self.md_html_tags
                        ):
                            close_name = cm.group(2).lower()
                            while self.md_html_tags and self.md_html_tags.pop() != close_name:
                                pass
                        self.can_indent = True
                        return
                self.html_closer, self.html_col = "", container_col
            elif closer == "<!--":
                if lines is None and raw_html_lines is not None:
                    raw_html_lines.add(k)
                html_start = line.find("<!--")
                if (open_idx := _unclosed_html_comment(line[html_start:])) != -1:
                    if lines is not None:
                        lines[k] = line[: html_start + open_idx] + " " * (len(line) - html_start - open_idx)
                    self.html_closer, self.html_col = "<!--", container_col
                else:
                    self.can_indent = True
            elif (pos := _html_block_close_end(line, closer)) != -1:
                if lines is None and raw_html_lines is not None:
                    raw_html_lines.add(k)
                if lines is not None:
                    lines[k] = " " * pos + line[pos:]
                    if lines[k].strip(" \t\r") and raw_html_lines is not None:
                        raw_html_lines.add(k)
                self.can_indent = True
            else:
                if lines is None and raw_html_lines is not None:
                    raw_html_lines.add(k)
                if lines is not None:
                    lines[k] = " " * len(line)
                self.html_closer, self.html_col = closer, container_col
            return

        allow_indented = self.max_indent is None
        if (allow_indented or content_lead <= 3) and (
            opened := open_fence(rel_content, allow_indented=allow_indented)
        ) is not None:
            self._flush_para()
            if lines is not None:
                lines[k] = " " * len(line)
            findent, marker, tag = opened
            cur_base = self.list_cols[-1] if self.list_cols else 0
            container_col = cur_base if self.max_indent is not None else cur_base + (content_lead // 4) * 4
            fprefix = f"{prefix}{expanded[:off]}" if (prefix or off) else ""
            full_indent = findent if fprefix else " " * (base + len(findent))
            self.fence = (k, fprefix, full_indent, marker, tag, container_col + 3, container_col)
            self.in_table = False
            return

        if content_lead <= 3 and (ATX_HEADING.match(rel_content) or THEMATIC_BREAK.match(rel_content)):
            self._flush_para()
            self.can_indent, self.in_table = True, False
            return

        if prev_in_para and prev_table_cols and not off and _table_delim_cols(rel_content) == prev_table_cols:
            self.para_lines.pop()
            self._flush_para(strip_refs=False)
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

        self.para_lines.append((k, rel_content))
        self.prev_table_cols = _table_row_cols(rel_content)


def mask_markdown(text: str, *, inline_code: bool = True) -> str:
    """Replace Markdown fenced blocks, blockquotes, HTML comments/raw blocks, and optional inline code with spaces."""
    if not text:
        return ""
    lines = text.split("\n")
    table_lines, raw_html_lines, para_cont_lines = set(), set(), set()
    state = _BlockState(
        lines=lines, table_lines=table_lines, raw_html_lines=raw_html_lines, para_cont_lines=para_cont_lines
    )
    for k in range(len(lines)):
        state.step(lines[k], k)
    state.flush(len(lines) - 1)
    joined = "\n".join(lines)
    line_starts: list[int] = []
    pos = 0
    for line in lines:
        line_starts.append(pos)
        pos += len(line) + 1
    chars, i, n, block_limit, bracket_depth = list(joined), 0, len(joined), -1, 0
    open_containers: list[tuple[str, int, int]] = []  # (tag, start_pos, unclosed_fallback_end)
    open_counts: dict[str, int] = {}
    container_spans: list[tuple[int, int]] = []
    code_suppress_until = 0

    def _blank(start: int, stop: int) -> None:
        for p in range(start, stop):
            if chars[p] != "\n":
                chars[p] = " "

    def _in_raw_html(pos: int) -> bool:
        return bool(raw_html_lines) and (bisect.bisect_right(line_starts, pos) - 1) in raw_html_lines

    def _ensure_block(pos: int) -> int:
        nonlocal block_limit, bracket_depth
        if pos >= block_limit:
            block_limit = _inline_block_end(joined, pos, line_starts, table_lines, raw_html_lines, para_cont_lines)
            bracket_depth = 0
        return block_limit

    while i < n:
        if chars[i] == "\\" and i + 1 < n and chars[i + 1] in ASCII_PUNCT:
            i += 2  # CommonMark backslash escape never starts a code span or HTML comment
            continue
        if chars[i] == "`":
            if open_counts.get("pre", 0) > 0 or (open_counts.get("code", 0) > 0 and i < code_suppress_until):
                i += 1
                continue
            if _in_raw_html(i):
                nl = joined.find("\n", i)
                span_limit = nl if nl != -1 else n
            else:
                span_limit = _ensure_block(i)
            nxt, matched_end = _close_code_span(joined, i, span_limit)
            if matched_end and (inline_code or "\n" in joined[i:matched_end]):
                _blank(i, matched_end)
            i = nxt
            continue
        if chars[i] == "[" and not _in_raw_html(i):
            _ensure_block(i)
            bracket_depth += 1
            i += 1
            continue
        if (
            chars[i] in "hHfFw"
            and not _in_raw_html(i)
            and open_counts.get("pre", 0) == 0
            and not (open_counts.get("code", 0) > 0 and i < code_suppress_until)
        ):
            limit = _ensure_block(i)
            in_table = bool(table_lines) and (bisect.bisect_right(line_starts, i) - 1) in table_lines
            if bracket_depth == 0 and (end := _gfm_autolink_end(joined, i, limit, in_table=in_table)):
                _blank(i, end)
                i = end
                continue
        if joined.startswith("<!--", i):
            limit = _ensure_block(i)
            in_raw = _in_raw_html(i)
            if (end := _html_comment_end(joined, i, n if in_raw else limit)) != -1:
                _blank(i, end)
                i = end
            elif in_raw:
                _blank(i, n)
                i = n
            else:
                i += 4
            continue
        if chars[i] == "<":
            if open_containers and joined.startswith("</", i) and (m := HTML_TAG_NAME.match(joined, i, n)):
                close_tag = m.group(2).lower()
                if open_counts.get(close_tag, 0) > 0 and (cm := HTML_MASKED_CLOSE[close_tag].match(joined, i, n)):
                    while open_containers:
                        top_tag, start_pos, _ = open_containers.pop()
                        open_counts[top_tag] -= 1
                        if top_tag == close_tag:
                            container_spans.append((start_pos, cm.end()))
                            break
                    if open_counts.get("code", 0) == 0:
                        code_suppress_until = 0
                    i = cm.end()
                    continue
            limit = _ensure_block(i)
            tag_end, open_tag = _html_tag_end(joined, i, limit)
            if tag_end:
                if open_tag in HTML_RAW_TAGS:
                    m = HTML_MASKED_CLOSE[open_tag].search(joined, tag_end, n)
                    end = m.end() if m else n
                    _blank(i, end)
                    i = end
                    continue
                if open_tag in HTML_MASKED_CLOSE:
                    fallback = n if open_tag in HTML_BLOCK_MASK_TAGS else limit
                    open_containers.append((open_tag, i, fallback))
                    open_counts[open_tag] = open_counts.get(open_tag, 0) + 1
                    if open_tag == "code":
                        code_suppress_until = max(code_suppress_until, fallback)
                    i = tag_end
                    continue
                _blank(i, tag_end)
                i = tag_end
                continue
        if chars[i] == "]":
            if _in_raw_html(i):
                i += 1
                continue
            limit = _ensure_block(i)
            bracket_depth = max(0, bracket_depth - 1)
            if end := _inline_link_dest_end(joined, i, limit):
                _blank(i + 1, end)
                i = end
                continue
        i += 1
    container_spans.extend((start_pos, fallback) for _, start_pos, fallback in open_containers)
    if container_spans:
        merged_end = 0
        for start_pos, stop_pos in sorted(container_spans):
            if stop_pos > merged_end:
                _blank(max(start_pos, merged_end), stop_pos)
                merged_end = stop_pos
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
