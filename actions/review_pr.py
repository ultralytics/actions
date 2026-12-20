# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import quote

from .utils import (
    ACTIONS_CREDIT,
    COMMON_EXCLUDED_DIRS,
    GITHUB_API_URL,
    MAX_PROMPT_CHARS,
    Action,
    format_skipped_files_dropdown,
    format_skipped_files_note,
    get_agent_response,
    get_review_model,
    json_schema_format,
    parse_diff_path,
    remove_html_comments,
    sanitize_ai_text,
    should_skip_file,
)
from .utils.common_utils import is_added_diff_header

REVIEW_MARKER = "## 🔍 PR Review"
ERROR_MARKER = "⚠️ Review generation encountered an error"
EMOJI_MAP = {"CRITICAL": "❗", "HIGH": "⚠️", "MEDIUM": "💡", "LOW": "📝", "SUGGESTION": "💭"}
MAX_CONTEXT_FILE_CHARS = 30000
MAX_REVIEW_COMMENTS = 8
MAX_TOOL_OUTPUT_CHARS = 40000
MAX_TOOL_FILE_LINES = 400
MAX_AGENT_TURNS = 24
REVIEW_PROMPT_CHARS = MAX_PROMPT_CHARS * 3  # agent turns cache the prompt and page any remaining diff via read_diff
MAX_HISTORY_REVIEWS = 5  # prior reviews included in the prompt (the full history stays available via the tool)
MAX_HISTORY_ITEM_CHARS = 8000  # per prior review or response, enough for a full summary plus its findings log
MAX_HISTORY_CHARS = 20000
REVIEW_COST_SOFT_LIMIT = 5.00  # quality-first budget; stop requesting tools after this soft limit
SEVERITY_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "SUGGESTION": 4, None: 5}


def _clip_tool_output(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """Limit model-facing tool output size."""
    return text if len(text) <= limit else f"{text[:limit].rstrip()}\n... (truncated)"


def _match_glob(path: str, pattern: str | None) -> bool:
    """Match a repo-relative path against a glob, supporting independent `**` segments for zero or more directories."""
    if not pattern:
        return True
    pat = (pattern[2:] if pattern.startswith("./") else pattern) + ("*" if pattern.endswith("/") else "")
    if "**" not in (parts := pat.split("/")):
        return fnmatch(path, pat)
    states = {0}
    for seg in [*path.split("/"), None]:
        while nxt := {i + 1 for i in states if i < len(parts) and parts[i] == "**"} - states:
            states |= nxt
        if seg is None:
            return len(parts) in states
        states = {
            t
            for i in states
            if i < len(parts)
            for t in ((i,) if parts[i] == "**" else (i + 1,) if fnmatch(seg, parts[i]) else ())
        }
    return False


def _head_blobs(event: Action | None, head_sha: str | None, local_checkout: bool) -> tuple[dict[str, int | None], bool]:
    """Return `({path: size}, truncated)` for every blob at `head_sha` from local Git objects or the GitHub tree API."""
    if local_checkout:
        result = subprocess.run(["git", "ls-tree", "-rlz", head_sha], capture_output=True, check=True)
        return {
            path.decode("utf-8", errors="replace"): int(meta.split()[-1])
            for entry in result.stdout.split(b"\0")
            for meta, _, path in (entry.partition(b"\t"),)
            if path and meta.split()[1] == b"blob"
        }, False
    response = event.get(f"{GITHUB_API_URL}/repos/{event.repository}/git/trees/{head_sha}?recursive=1")
    if response.status_code != 200:
        raise RuntimeError(f"list_files failed: HTTP {response.status_code}")
    payload = response.json()
    return {
        t["path"]: t["size"] if isinstance(t.get("size"), int) else None
        for t in payload.get("tree", [])
        if t.get("type") == "blob"
    }, bool(payload.get("truncated"))


def _blob_size(
    event: Action | None, sha: str, path: str, blobs: dict[str, int | None], truncated: bool, limit: int
) -> int | None:
    """Return byte size of `path` at `sha`, or None if absent/unverifiable; raises if lookup fails."""
    if (size := blobs.get(path)) is not None:
        return size
    if path not in blobs and not truncated:
        return None
    if not event:
        raise RuntimeError(f"cannot verify size of {path} without GitHub client")
    r = event.get(
        f"{GITHUB_API_URL}/repos/{event.repository}/contents/{quote(path)}?ref={sha}", expected_status=[200, 403, 404]
    )
    if r.status_code == 200 and isinstance(meta := r.json(), dict):
        return meta["size"] if isinstance(meta.get("size"), int) else None
    if r.status_code == 404:
        return None
    if r.status_code == 403 and "too_large" in (r.text or ""):
        return limit + 1
    raise RuntimeError(f"contents lookup failed for {path}: HTTP {r.status_code}")


def _clip(text: str, limit: int | None) -> str:
    """Clip text to at most limit characters, or return it unchanged when no limit is given."""
    return text if not limit or len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


def _build_review_history(
    reviews: list[dict], comments: list[dict], bot_username: str | None, other_reviews: list[dict] | None = None
) -> dict:
    """Capture prior bot reviews and the responses to them; each review body carries its own findings log."""
    parents = {comment.get("id"): comment for comment in comments}
    owned_ids = {review.get("id") for review in reviews}
    prior = []
    for num, review in enumerate(reviews, 1):
        body = re.sub(rf"{re.escape(REVIEW_MARKER)} *\d*", "", review.get("body") or "").replace(ACTIONS_CREDIT, "")
        if ERROR_MARKER in body:  # failed reviews carry tracebacks, not findings
            continue
        prior.append(
            {
                "number": num,
                "commit": (review.get("commit_id") or "")[:7],
                "body": body.split("<details><summary>📋 Skipped")[0].strip(),
            }
        )

    replies, others = [], []
    for review in other_reviews or []:
        login = (review.get("user") or {}).get("login")
        body = (review.get("body") or "").strip()
        if body and (not bot_username or login != bot_username):
            assoc = review.get("author_association") or "NONE"
            others.append(
                (
                    review.get("submitted_at") or "",
                    f"- review ({review.get('state') or 'COMMENTED'}) @{login or 'ghost'} ({assoc}): {body}",
                )
            )
    for comment in comments:
        login = (comment.get("user") or {}).get("login")
        if bot_username and login == bot_username:
            continue
        parent = parents.get(comment.get("in_reply_to_id")) or {}
        line = comment.get("line") or comment.get("original_line") or 0
        entry = f"- {comment.get('path')}:{line} @{login or 'ghost'} ({comment.get('author_association') or 'NONE'})"
        body = (comment.get("body") or "").strip()
        if parent.get("pull_request_review_id") in owned_ids:  # a reply to one of our own findings
            replies.append(f'{entry} on "{_clip((parent.get("body") or "").strip(), 120)}": {body}')
        else:
            others.append((comment.get("created_at") or "", f"{entry}: {body}"))
    ordered_others = [entry for _, entry in sorted(others, key=lambda item: item[0])]
    return {"reviews": prior, "replies": replies, "others": ordered_others, "total_reviews": len(reviews)}


def _fit(entries: list[str], budget: int | None, separator: int = 1) -> tuple[list[str], int]:
    """Keep the newest entries that fit the budget, oldest first, with the count of those dropped."""
    kept, used = [], 0
    for entry in reversed(entries):
        cost = len(entry) + (separator if kept else 0)  # separators only sit between entries
        if budget is not None and used + cost > budget:
            break
        kept.append(entry)
        used += cost
    return kept[::-1], len(entries) - len(kept)


def _format_review_history(
    history: dict, limit: int | None = None, clip: int | None = None, budget: int | None = None
) -> str:
    """Render prior reviews and the responses to them as review context, oldest dropped first when over budget."""
    sections = []
    share = budget // 4 if budget else None  # each response section gets a quarter, leaving half for the reviews
    for title, key in (("Other review comments on this PR", "others"), ("Replies to your findings", "replies")):
        if entries := history.get(key):
            kept, dropped = _fit([_clip(e, share or clip) for e in entries], share)  # clipped to fit, never dropped
            note = f" ({dropped} older comment(s) omitted for length)" if dropped else ""
            sections.append(f"### {title}{note}\n" + "\n".join(kept))

    reviews = history.get("reviews") or []
    shown = reviews[-limit:] if limit else reviews
    remaining = max(0, budget - sum(len(s) + 2 for s in sections)) if budget else None
    rendered = []
    for r in shown:
        heading = f"### Review {r['number']} (commit {r['commit']})\n"
        body_limit = max(1, remaining - len(heading)) if remaining is not None else None
        review_clip = min(clip, body_limit) if (clip and body_limit) else (clip or body_limit)
        rendered.append(f"{heading}{_clip(r['body'], review_clip)}")
    kept, dropped = _fit(rendered, remaining, separator=2)
    if omitted := dropped + len(reviews) - len(shown):
        kept.insert(0, f"### {omitted} older review(s) omitted for length")
    return "\n\n".join(kept + sections)


def _fetch_head_file(event: Action, sha: str, path: str) -> str | None:
    """Fetch one file's text from the PR head via the GitHub contents API; None only if it does not exist (404)."""
    url = f"{GITHUB_API_URL}/repos/{event.repository}/contents/{quote(path)}?ref={sha}"
    headers = {**event.headers, "Accept": "application/vnd.github.raw+json"}
    response = event.get(url, headers=headers, expected_status=[200, 403, 404])
    if response.status_code == 200:
        content_type = response.headers.get("Content-Type", "") if response.headers else ""
        if isinstance(content_type, str) and content_type.startswith("application/json"):  # dirs/submodules ignore raw
            raise ValueError(path)
        return response.text
    if response.status_code == 404:
        return None
    if response.status_code == 403 and "too_large" in (response.text or ""):
        raise OverflowError(path)
    raise RuntimeError(f"fetch failed for {path} at PR head: HTTP {response.status_code}")


def _read_head_file(event: Action, head_sha: str | None, local_checkout: bool, path: str) -> str | None:
    """Read the reviewed commit from local Git objects when available, otherwise the GitHub API."""
    if not path or Path(path).is_absolute() or ".." in Path(path).parts or "\n" in path or "\r" in path:
        raise ValueError(path)
    if local_checkout:
        result = subprocess.run(
            ["git", "cat-file", "--batch", "--follow-symlinks"],
            input=f"{head_sha}:{path}\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=True,
        )
        header, _, content = result.stdout.partition("\n")
        if header.endswith(" missing"):
            return None
        if " blob " not in header:
            raise ValueError(path)
        return content[:-1]  # cat-file adds one newline after the blob
    if not (event and head_sha):
        return None
    return _fetch_head_file(event, head_sha, path)


def _split_augmented_diff_by_file(augmented_diff: str) -> dict[str, list[str]]:
    """Split an augmented diff into per-file chunks."""
    chunks, current_file = {}, None
    for line in augmented_diff.split("\n"):
        if line.startswith("diff --git"):
            current_file = parse_diff_path(line)
            if current_file:
                chunks[current_file] = []
        if current_file:
            chunks[current_file].append(line)
    return chunks


def _find_oversized_added_files(
    diff_chunks: dict[str, list[str]],
    skipped_files: list[str],
    event: Action | None,
    head_sha: str | None,
    local_checkout: bool,
    blob_cache: list | None = None,
    limit: int = 1_000_000,
) -> list[tuple[str, int]] | None:
    """Return newly added files larger than `limit` bytes, or None when candidate sizes could not be verified."""
    added = {p for p, lines in diff_chunks.items() if is_added_diff_header(lines[1:])}
    added_skipped = getattr(event, "_added_skipped_files", None)
    candidates = sorted(added | set(added_skipped if isinstance(added_skipped, (list, set)) else skipped_files))
    if not candidates:
        return []
    if not head_sha or (not local_checkout and not event):
        return None
    try:
        blobs, truncated = _head_blobs(event, head_sha, local_checkout)
        if blob_cache is not None:
            blob_cache.append((blobs, truncated))
        oversized = []
        for p in candidates:
            if (sz := _blob_size(event, head_sha, p, blobs, truncated, limit)) is None:
                return None  # identified addition missing from tree/API: fail closed so approval is never granted
            if sz > limit:
                oversized.append((p, sz))
        return oversized
    except Exception:
        return None


def build_review_agent_tools(
    diff_files: dict | None = None,
    augmented_diff: str = "",
    event: Action = None,
    head_sha: str | None = None,
    local_checkout: bool = False,
    review_history: dict | None = None,
    skipped_files: list[str] | None = None,
    blob_cache: list | None = None,
    diff_chunks: dict[str, list[str]] | None = None,
) -> tuple[list[dict], dict]:
    """Build read-only tools for the review commit, using local Git objects when available."""
    diff_files = diff_files or {}
    review_history = review_history or {}
    diff_chunks = _split_augmented_diff_by_file(augmented_diff) if diff_chunks is None else diff_chunks
    lock = threading.Lock()
    blobs_cache = list(blob_cache or [])  # cached [(blobs_dict, truncated)] for head_sha
    discussion = []  # cached PR discussion comments

    def _reviewable_blobs(path_glob=None) -> tuple[list[tuple[str, int]], bool]:
        """Return cached reviewable `(path, size)` entries and API truncation flag for `head_sha`."""
        with lock:
            if not blobs_cache:
                blobs_cache.append(_head_blobs(event, head_sha, local_checkout))
            blobs, truncated = blobs_cache[0]
        return [
            (p, sz)
            for p, sz in blobs.items()
            if _match_glob(p, path_glob)
            and not should_skip_file(p)
            and not any(part in COMMON_EXCLUDED_DIRS for part in Path(p).parent.parts)
        ], truncated

    def read_file(path: str, start_line=None, end_line=None) -> str:
        """Read a bounded line range from a file at the PR head."""
        if should_skip_file(path):
            return f"{path} is skipped because it is generated, vendored, or too large."
        try:
            text = _read_head_file(event, head_sha, local_checkout, path)
        except OverflowError:
            return f"{path} is skipped because it is generated, vendored, or too large."
        except ValueError:
            return f"{path} is not a readable file at the PR head."
        if text is None:
            return f"{path} does not exist at the PR head."
        if len(text) > 500_000:
            return f"{path} is skipped because it is generated, vendored, or too large."
        lines = text.replace("\r\n", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        start = max(1, int(start_line or 1))
        end = min(len(lines), int(end_line or len(lines)), start + MAX_TOOL_FILE_LINES - 1)
        if end < start:
            return f"{path} has no lines in requested range {start}-{end}."
        numbered = "\n".join(f"{i:>5}: {lines[i - 1]}" for i in range(start, end + 1))
        return _clip_tool_output(
            f"{path}:{start}-{end}{f' (of {len(lines)} lines)' if end < len(lines) else ''}\n{numbered}"
        )

    def list_files(path_glob=None) -> str:
        """List files at the PR head matching an optional glob."""
        if not local_checkout and not (event and head_sha):
            return "list_files is unavailable: no PR head to list from."
        entries, truncated = _reviewable_blobs(path_glob)
        files = sorted(path for path, _ in entries)
        result = "\n".join(files[:300]) if files else "No matching files found."
        if len(files) > 300:
            result += f"\n... (showing 300 of {len(files)} files; pass path_glob to narrow)"
        if truncated:
            result += "\n... (repository tree truncated by GitHub API; listing may be incomplete)"
        return _clip_tool_output(result)

    def search_repo(query: str, path_glob=None) -> str:
        """Search committed repository text for agent review context."""
        if not query:
            return "query is required."
        entries, _ = _reviewable_blobs(path_glob)
        files = [path for path, size in entries if size is not None and size <= 500_000]
        matches = []
        batches, batch, batch_chars = [], [], 0
        for path in files:
            if batch and (len(batch) >= 1000 or batch_chars + len(path) + 3 > 24_000):
                batches.append(batch)
                batch, batch_chars = [], 0
            batch.append(path)
            batch_chars += len(path) + 3  # keep serialized argv well below Windows' 32,767-char limit
        if batch:
            batches.append(batch)
        for chunk in batches:
            with subprocess.Popen(
                ["git", "--literal-pathspecs", "grep", "-nIzFe", query, head_sha, "--", *chunk],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="ignore",
            ) as process:
                for match in process.stdout:
                    path, _, rest = match.rstrip("\n").partition("\0")
                    matches.append(f"{path[len(head_sha) + 1 :]}:{rest.replace(chr(0), ':', 1)}")
                    if len(matches) >= 200 or sum(map(len, matches)) >= MAX_TOOL_OUTPUT_CHARS:
                        process.terminate()
                        process.wait()
                        return _clip_tool_output("\n".join(matches))
                if process.wait() not in (0, 1):
                    raise RuntimeError(process.stderr.read())
        return _clip_tool_output("\n".join(matches)) if matches else "No matches found."

    def list_changed_files(path_glob=None) -> str:
        """List changed files in this PR with added/removed line counts."""
        skipped_set = set(skipped_files or [])
        rows = [
            *(
                f"{p} (+{len(diff_files[p]['RIGHT'])}/-{len(diff_files[p]['LEFT'])})"
                for p in sorted(diff_files)
                if _match_glob(p, path_glob)
            ),
            *(f"{p} (diff omitted)" for p in skipped_files or [] if _match_glob(p, path_glob)),
            *(
                f"{p} (rename/mode/binary change)"
                for p in sorted(diff_chunks)
                if p not in diff_files and p not in skipped_set and _match_glob(p, path_glob)
            ),
        ]
        return _clip_tool_output("\n".join(rows)) if rows else "No changed files found."

    def read_diff(path: str, start_line=None, end_line=None) -> str:
        """Read the line-numbered augmented diff for one changed file."""
        if path not in diff_chunks:
            if path in (skipped_files or []):
                return f"{path} changed, but its diff was omitted."
            return f"{path} is not in the changed-file diff."
        lines = diff_chunks[path]
        start = max(1, int(start_line or 1))
        end = min(len(lines), int(end_line or len(lines)))
        if end < start:
            return f"{path} has no diff lines in requested range {start}-{end}."
        return _clip_tool_output(f"{path} diff:{start}-{end}\n" + "\n".join(lines[start - 1 : end]))

    def read_pr_conversation() -> str:
        """Read every prior review of this PR in full, plus the discussion on it."""
        with lock:
            if event and (pr_number := (event.pr or {}).get("number")) and not discussion:
                url = f"{GITHUB_API_URL}/repos/{event.repository}/issues/{pr_number}/comments"
                discussion.append(
                    [
                        f"@{(c.get('user') or {}).get('login') or 'ghost'}: {_clip((c.get('body') or '').strip(), 1000)}"
                        for c in event.paginate(url, hard=True)
                    ]
                )
        comments = discussion[0] if discussion else []
        disc_reserve = min(sum(len(c) + 1 for c in comments) + 160, MAX_TOOL_OUTPUT_CHARS // 4) if comments else 0
        hist = _format_review_history(review_history, budget=MAX_TOOL_OUTPUT_CHARS - disc_reserve)
        disc_budget = max(0, MAX_TOOL_OUTPUT_CHARS - (len(hist) + 2 if hist else 0) - 80)
        kept, dropped = _fit(comments, disc_budget)
        disc = (
            f"### PR discussion comments{f' ({dropped} older comment(s) omitted for length)' if dropped else ''}\n"
            + "\n".join(kept)
            if kept
            else ""
        )
        return _clip_tool_output("\n\n".join(p for p in (hist, disc) if p))

    def _tool(name: str, description: str, **props) -> dict:
        return {
            "type": "function",
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": list(props),
                "additionalProperties": False,
            },
            "strict": True,
        }

    def _p(ptype, description: str) -> dict:
        return {"type": ptype, "description": description}

    specs = [
        (
            list_changed_files,
            "List changed paths, including files with omitted diffs. Use this when the PR has many files or the initial diff is truncated so every changed file can be considered.",
            {"path_glob": _p(["string", "null"], "Optional changed-file glob, or null.")},
        ),
        (
            read_diff,
            "Read the line-numbered augmented diff for one changed file. Use this to inspect changed hunks that were not included in the initial prompt or to recover exact R/L line numbers for inline comments.",
            {
                "path": _p("string", "Changed file path from list_changed_files."),
                "start_line": _p(["integer", "null"], "1-based diff output line, or null."),
                "end_line": _p(["integer", "null"], "1-based diff output line, or null."),
            },
        ),
        (
            read_pr_conversation,
            "Read every earlier review of this PR in full - their summaries, inline findings, and the replies to them - plus the PR discussion comments. Use this before repeating, contradicting, or reversing an earlier finding, and whenever the PRIOR REVIEWS excerpt in the prompt is truncated.",
            {},
        ),
        (
            read_file,
            "Read a bounded line range from a repository file at the PR head, including unchanged files such as pyproject.toml, tests, configs, and shared helpers. Use this to verify changed code or nearby definitions before making a review finding.",
            {
                "path": _p("string", "Repository-relative file path."),
                "start_line": _p(["integer", "null"], "1-based first line, or null."),
                "end_line": _p(["integer", "null"], "1-based last line, or null."),
            },
        ),
        (
            search_repo,
            "Search the checked-out repository. Use focused literal strings to find related definitions, dependencies, tests, config, or prior patterns before deciding whether a diff hunk is wrong.",
            {
                "query": _p("string", "Literal string to search for."),
                "path_glob": _p(["string", "null"], "Optional glob, or null."),
            },
        ),
        (
            list_files,
            "List repository files matching an optional glob when you need to locate related files.",
            {"path_glob": _p(["string", "null"], "Optional glob, or null.")},
        ),
    ]
    active = [(fn, desc, props) for fn, desc, props in specs if local_checkout or fn is not search_repo]
    tools = [{"type": "web_search"}, *(_tool(fn.__name__, desc, **props) for fn, desc, props in active)]
    handlers = {fn.__name__: fn for fn, _, _ in active}
    return tools, handlers


def get_repo_guidelines(
    model: str = "", event: Action = None, head_sha: str | None = None, local_checkout: bool = False
) -> str:
    """Read repository guidelines (one agent file + CONTRIBUTING.md) from the PR head."""
    guidelines = []
    # Prefer CLAUDE.md for Anthropic models, AGENTS.md for others; load only one, never both
    agent_prefs = ("CLAUDE.md", "AGENTS.md") if "claude" in model.lower() else ("AGENTS.md", "CLAUDE.md")
    for filename in ("CONTRIBUTING.md", *agent_prefs):
        try:
            content = (_read_head_file(event, head_sha, local_checkout, filename) or "")[:MAX_CONTEXT_FILE_CHARS]
        except (ValueError, OverflowError) as e:  # non-file or >1 MB; let API/git retrieval errors propagate
            print(f"Skipping unreadable guideline {filename}: {e}")
            continue
        if content:
            guidelines.append(f"### {filename}\n~~~\n{content}\n~~~")
            print(f"Loaded {filename} ({len(content)} chars) for review context")
            if filename in agent_prefs:
                break  # Only load one agent guidelines file
    return f"PROJECT GUIDELINES:\n{chr(10).join(guidelines)}\n\n" if guidelines else ""


def parse_diff_files(diff_text: str) -> tuple[dict, str]:
    """Parse diff and return file mapping with line numbers AND augmented diff with explicit line numbers.

    Structure: files[file]["RIGHT"][line] -> str (added line text) files[file]["LEFT"][line] -> str (removed line text)
    files[file]["_HUNK"]["RIGHT"][line] -> int (hunk id) files[file]["_HUNK"]["LEFT"][line] -> int (hunk id)
    """
    files, current_file, new_line, old_line = {}, None, 0, 0
    augmented_lines, hunk_id = [], -1

    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            current_file = parse_diff_path(line)
            new_line, old_line, hunk_id = 0, 0, -1
            if current_file:
                files[current_file] = {"RIGHT": {}, "LEFT": {}, "_HUNK": {"RIGHT": {}, "LEFT": {}}}
            augmented_lines.append(line)
        elif line.startswith("@@") and current_file:
            if match := re.search(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)?", line):
                old_line, new_line = int(match.group(1)), int(match.group(2))
                hunk_id += 1
            augmented_lines.append(line)
        elif current_file and (new_line > 0 or old_line > 0):
            if line.startswith("+"):
                files[current_file]["RIGHT"][new_line] = line[1:]
                files[current_file]["_HUNK"]["RIGHT"][new_line] = hunk_id
                augmented_lines.append(f"R{new_line:>5} {line}")  # Prefix with RIGHT line number
                new_line += 1
            elif line.startswith("-"):
                files[current_file]["LEFT"][old_line] = line[1:]
                files[current_file]["_HUNK"]["LEFT"][old_line] = hunk_id
                augmented_lines.append(f"L{old_line:>5} {line}")  # Prefix with LEFT line number
                old_line += 1
            elif line.startswith(" "):
                augmented_lines.append(f"       {line}")  # Context line, no number
                new_line += 1
                old_line += 1
            else:
                augmented_lines.append(line)
        else:
            augmented_lines.append(line)

    files = {path: sides for path, sides in files.items() if sides["RIGHT"] or sides["LEFT"]}
    return files, "\n".join(augmented_lines)


def generate_pr_review(
    repository: str,
    diff: tuple[str, list[str]],
    pr_title: str,
    pr_description: str,
    event: Action = None,
    head_sha: str | None = None,
    review_history: dict | None = None,
) -> dict:
    """Generate comprehensive PR review with line-specific comments and overall assessment."""
    diff_text, skipped_files = diff
    review_history = review_history or {}
    prior_reviews = review_history.get("reviews") or []
    head_sha = head_sha or (event.pr["head"]["sha"] if event else None)
    if diff_text.startswith("ERROR:"):
        return {"comments": [], "summary": f"{ERROR_MARKER}: {diff_text}", "head_sha": head_sha}
    if not diff_text:
        if skipped_files:
            return {
                "comments": [],
                "summary": f"All {len(skipped_files)} changed files are generated/vendored (skipped review)",
                "skipped_files": skipped_files,
                "head_sha": head_sha,
            }
        return {"comments": [], "summary": "No changes detected in diff", "head_sha": head_sha}

    diff_files, augmented_diff = parse_diff_files(diff_text)
    if not diff_files:
        return {"comments": [], "summary": "No reviewable text changes detected in diff", "head_sha": head_sha}

    file_list = list(diff_files.keys())
    lines_changed = sum(len(sides["RIGHT"]) + len(sides["LEFT"]) for sides in diff_files.values())

    # Read model-appropriate guidelines from the PR head for project-specific review context
    review_model = get_review_model()
    local_checkout = _verified_local_checkout(head_sha)
    if head_sha:
        print(f"Reviewing PR head {head_sha[:7]} ({'local checkout' if local_checkout else 'via GitHub API'})")
    guidelines_section = get_repo_guidelines(review_model, event, head_sha, local_checkout)
    diff_chunks = _split_augmented_diff_by_file(augmented_diff)
    blob_cache = []
    oversized_added_files = _find_oversized_added_files(
        diff_chunks, skipped_files, event, head_sha, local_checkout, blob_cache
    )

    # Carry prior reviews and human comments forward so findings are not repeated, contradicted, or silently reversed
    history_section = ""
    if prior_reviews or review_history.get("others") or review_history.get("replies"):
        excerpt = _format_review_history(
            review_history, limit=MAX_HISTORY_REVIEWS, clip=MAX_HISTORY_ITEM_CHARS, budget=MAX_HISTORY_CHARS
        )
        heading = "PRIOR REVIEWS OF THIS PR (oldest first)" if prior_reviews else "EXISTING PR COMMENTS"
        history_section = f"{heading}:\n{excerpt}\n\n"
        print(f"Loaded {len(prior_reviews)} prior review(s) ({len(history_section)} chars) for review context")

    diff_budget = max(1000, REVIEW_PROMPT_CHARS - len(guidelines_section) - len(history_section))
    diff_truncated = len(augmented_diff) > diff_budget
    cut = augmented_diff.rfind("\n", 0, diff_budget) if diff_truncated else -1
    diff_excerpt = (
        f"{augmented_diff[: cut if cut > 0 else diff_budget]}\n... (diff truncated; use list_changed_files and read_diff)"
        if diff_truncated
        else augmented_diff
    )
    oversized_note = (
        "\n\nOVERSIZED ADDED FILES (> 1 MB — DO NOT APPROVE):\n"
        + "\n".join(f"- `{p}` ({sz / 1_000_000:.2f} MB)" for p, sz in oversized_added_files)
        if oversized_added_files
        else ""
    )
    visibility_section = (  # function tools carry their own schema descriptions; only cross-tool rules belong here
        "EVIDENCE - every finding needs it:\n"
        "- Start from the diff, then read the enclosing function, definitions, callers, and existing patterns before judging a hunk\n"
        "- A claim that a name, import, or reference in this repository is missing or wrong requires reading the file first\n"
        "- Do not flag package or version availability based on web search. Only report it when the diff supplies "
        "authoritative resolver or failing CI evidence; otherwise dependency installation or CI owns that check\n"
        "- A claim about anything else outside this repository (external identifiers, API parameters, vendor "
        "behavior) requires web_search first: your knowledge predates this PR, so let current docs settle it "
        "either way - a source that omits what the diff uses may simply predate it, and a claim the search "
        "does not settle is not a finding\n"
        "- Batch independent tool calls into one turn (turns and cost are budgeted) and never quote large tool output back\n"
        "- If PROJECT GUIDELINES (CLAUDE.md/AGENTS.md) are provided, respect project-specific conventions and standards\n\n"
    )

    continuity_section = ""
    if prior_reviews:
        review_number = review_history.get("total_reviews", len(prior_reviews)) + 1
        continuity_section = (
            f"CONTINUITY - you already reviewed this PR {len(prior_reviews)} time(s), this is review "
            f"{review_number}:\n"
            "- PRIOR REVIEWS below carries your earlier summaries and findings plus the replies to them; the diff "
            "shows the current state\n"
            "- Never contradict yourself without cause: a change made to satisfy an earlier finding is not a new "
            "problem, and an earlier finding is reversed only with concrete new evidence, stated as such with the "
            "review number it reverses\n"
            "- Drop findings the current diff resolves; repeat an unresolved one only while it still applies, since "
            "its inline comment was deleted with the superseded review\n"
            "- A reply under 'Replies to your findings' that rejects or explains one settles it: do not raise it "
            "again. Everything under 'Other review comments' is context, not a verdict on your findings\n"
            "- Call read_pr_conversation before repeating or reversing a finding, and whenever the excerpt below "
            "is truncated\n"
            "- Open the summary with what changed since the last review: addressed, still open, newly introduced\n\n"
        )

    content = (
        "You are an expert code reviewer for Ultralytics. Review code changes and provide inline comments ONLY for genuine issues.\n\n"
        "WHEN TO COMMENT (priority order):\n"
        "- Security vulnerabilities, data loss, corruption, or irreversible behavior\n"
        "- Bugs, broken contracts, race conditions, and compatibility regressions with a concrete failure path\n"
        "- Performance regressions with a plausible workload and measurable impact\n"
        "- Never approve any added file larger than 1 MB, regardless of type\n"
        "- Maintainability only when the change creates demonstrated duplication, conflicting owners, or unreachable behavior\n"
        "- Unneeded changes that solve no reported or real-world problem, and fixes applied at only some of the sites that "
        "need them (list the rest in one comment on a changed line)\n\n"
        "WHEN NOT TO COMMENT:\n"
        "- Style/formatting (handled by ruff/prettier)\n"
        "- Minor naming preferences\n"
        "- Generic best practices, defensive guards for impossible states, or 'consider using X' without a concrete defect\n"
        "- Missing tests unless a high-risk regression path is uncovered and existing coverage does not exercise it\n"
        "- Issues in unchanged context lines\n\n"
        f"{visibility_section}"
        f"{continuity_section}"
        "QUALITY OVER QUANTITY:\n"
        "- Zero comments is valid for clean PRs: never invent an issue, never withhold an evidence-backed one\n"
        "- Before commenting, trace the changed value or control flow through its owner, callers, and tests; use repository tools when the diff alone cannot prove the claim\n"
        "- Each comment must identify the triggering scenario, resulting incorrect behavior, and smallest owner-level correction\n"
        "- Severity: CRITICAL enables compromise or broad irreversible loss; HIGH breaks a core path or loses data; MEDIUM breaks a realistic edge path; LOW is a bounded defect; SUGGESTION is non-blocking\n"
        "- Combine related issues into one comment\n"
        f"- Hard cap: {MAX_REVIEW_COMMENTS} comments maximum\n\n"
        "SUGGESTIONS:\n"
        "- Provide 'suggestion' field with ready-to-merge code when you can confidently fix the issue\n"
        "- Suggestions must be complete, working code with NO comments, placeholders, or explanations\n"
        "- Single-line fixes only: provide 'suggestion' without 'start_line' to replace the line at 'line'\n"
        "- Match the exact indentation of the original code\n"
        "- Avoid triple backticks (```) in suggestions as they break Markdown formatting\n\n"
        "SUMMARY: state the reviewed scope, the behavioral verdict, and any remaining risk in concise prose.\n\n"
        "DIFF LINE FORMAT (how to read line numbers):\n"
        '  R  123 +code here      <- \'R\' means RIGHT (new file), number is 123, use {"line": 123, "side": "RIGHT"}\n'
        '  L   45 -code here      <- \'L\' means LEFT (old file), number is 45, use {"line": 45, "side": "LEFT"}\n'
        "         context         <- no prefix = unchanged context, don't comment on these\n"
        "- Suggestions ONLY work on RIGHT (added) lines, never LEFT (removed) lines\n"
        "- ONLY use line numbers you see explicitly prefixed with R or L in the initial diff or read_diff output\n\n"
        "Return JSON: "
        '{"comments": [{"file": "exact/path", "line": N, "side": "RIGHT", "severity": "HIGH", "message": "..."}], "summary": "..."}\n\n'
        "JSON rules: exact paths (no ./), severity: CRITICAL|HIGH|MEDIUM|LOW|SUGGESTION\n"
    )

    stats_line = (
        f"Files with reviewable diffs: {len(file_list)} "
        f"({', '.join(file_list[:30])}{'...' if len(file_list) > 30 else ''}), Lines: {lines_changed}"
        + (
            "\nLarge PR: the diff below is truncated. Use list_changed_files and read_diff for remaining files."
            if diff_truncated
            else ""
        )
    )

    messages = [
        {"role": "system", "content": content},
        {
            "role": "user",
            "content": (
                f"Review this PR in https://github.com/{repository}:\n\n"
                f"TITLE:\n{pr_title}\n\n"
                f"BODY:\n{remove_html_comments(pr_description or '')[:8000]}\n\n"
                f"{stats_line}{oversized_note}\n\n"
                f"{guidelines_section}"
                f"{history_section}"
                f"DIFF:\n{diff_excerpt}{format_skipped_files_note(skipped_files)}\n\n"
                "Now review this diff according to the rules above. Return JSON with comments array and summary."
            ),
        },
    ]

    # Debug output for ultralytics/actions repo
    if repository == "ultralytics/actions":
        print(f"\nSystem prompt ({len(messages[0]['content'])} chars):\n{messages[0]['content']}\n")
        print(f"\nUser prompt ({len(messages[1]['content'])} chars):\n{messages[1]['content']}\n")

    try:
        comment_props = {
            "file": {"type": "string"},
            "line": {"type": "integer"},
            "side": {"type": "string", "enum": ["LEFT", "RIGHT"]},
            "severity": {"type": "string", "enum": ["CRITICAL", "HIGH", "MEDIUM", "LOW", "SUGGESTION"]},
            "message": {"type": "string"},
            "start_line": {"type": ["integer", "null"]},
            "suggestion": {"type": ["string", "null"]},
        }
        text_format = json_schema_format(
            "pr_review",
            {
                "comments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": comment_props,
                        "required": list(comment_props),
                        "additionalProperties": False,
                    },
                },
                "summary": {"type": "string"},
            },
        )
        tools, tool_handlers = build_review_agent_tools(
            diff_files,
            augmented_diff,
            event,
            head_sha,
            local_checkout,
            review_history,
            skipped_files,
            blob_cache,
            diff_chunks,
        )
        response = get_agent_response(
            messages,
            text_format=text_format,
            model=review_model,
            reasoning_effort="high",
            tools=tools,
            tool_handlers=tool_handlers,
            max_turns=MAX_AGENT_TURNS,
            max_cost=REVIEW_COST_SOFT_LIMIT,
            parallel_tools=True,  # review tools are read-only GitHub/diff reads, safe to batch concurrently
            retries=1,  # one transient failure on any of the sequential turns would otherwise abort the whole review
        )

        # Sanitize leaked tool-citation tokens from model output
        response["summary"] = sanitize_ai_text(response.get("summary", ""))
        for c in response.get("comments", []):
            if "message" in c:
                c["message"] = sanitize_ai_text(c["message"])

        print(json.dumps(response, indent=2))
        comments_before_filtering = len(response.get("comments", []))
        print(f"AI generated {comments_before_filtering} comments")

        # Validate, filter, and deduplicate comments
        unique_comments = {}
        for c in response.get("comments", []):
            file_path, line_num = c.get("file") or "", c.get("line", 0)
            if file_path.startswith("./"):
                file_path = c["file"] = file_path[2:]
            start_line, side = c.get("start_line"), (c.get("side") or "RIGHT").upper()
            if file_path not in diff_files or line_num not in (side_map := diff_files[file_path].get(side, {})):
                print(f"Filtered out {file_path}:{line_num} (side={side})")
                continue
            hunk_map = diff_files[file_path].get("_HUNK", {}).get(side, {})
            if c.get("suggestion") and (side == "LEFT" or start_line):  # GitHub rejects LEFT; single-line fixes only
                c.pop("suggestion", None)
                if side != "LEFT":
                    c.pop("start_line", None)
            if (start_line := c.get("start_line")) and (
                start_line >= line_num
                or start_line not in side_map
                or hunk_map.get(start_line) != hunk_map.get(line_num)
            ):
                c.pop("start_line", None)
            key = f"{file_path}:{side}:{line_num}"
            if key not in unique_comments or SEVERITY_RANK.get(c.get("severity"), 5) < SEVERITY_RANK.get(
                unique_comments[key].get("severity"), 5
            ):
                unique_comments[key] = c

        filtered_comments = sorted(
            unique_comments.values(),
            key=lambda c: (SEVERITY_RANK.get(c.get("severity"), 5), c.get("file") or "", c.get("line", 0)),
        )[:MAX_REVIEW_COMMENTS]

        response.update(
            {
                "comments": filtered_comments,
                "comments_before_filtering": comments_before_filtering,
                "diff_files": diff_files,
                "diff_truncated": diff_truncated,
                "oversized_added_files": oversized_added_files,
                "skipped_files": skipped_files,
                "head_sha": head_sha,
            }
        )
        print(f"Valid comments after filtering: {len(filtered_comments)}")
        return response

    except Exception as e:
        import traceback

        error_details = traceback.format_exc()
        print(f"Review generation failed: {e}\n{error_details}")
        clipped = error_details[-2500:]
        summary = (
            f"{ERROR_MARKER}: `{type(e).__name__}`\n\n"
            f"<details><summary>Debug Info</summary>\n\n```\n{clipped}\n```\n</details>"
        )
        return {"comments": [], "summary": summary, "head_sha": head_sha}


def _verified_local_checkout(head_sha: str | None) -> bool:
    """Check whether the reviewed commit is available locally, regardless of working-tree edits."""
    return (
        bool(head_sha)
        and subprocess.run(
            ["git", "cat-file", "-e", f"{head_sha}^{{commit}}"], capture_output=True, check=False
        ).returncode
        == 0
    )


def clear_previous_review(event: Action) -> tuple[dict, list[tuple[str, str | None]], list[str]]:
    """Capture prior bot reviews and return `(history, dismissals, stale_comment_urls)` without mutating yet."""
    pr_number, bot_username = event.pr.get("number"), event.get_username()
    reviews_base = f"{GITHUB_API_URL}/repos/{event.repository}/pulls/{pr_number}/reviews"
    reviews = event.paginate(reviews_base, hard=True)
    owned = [
        r
        for r in reviews
        if bot_username
        and (r.get("user") or {}).get("login") == bot_username
        and REVIEW_MARKER in (r.get("body") or "")
    ]
    comments = event.paginate(f"{GITHUB_API_URL}/repos/{event.repository}/pulls/{pr_number}/comments", hard=True)
    history = _build_review_history(owned, comments, bot_username, [r for r in reviews if r not in owned])
    owned_ids = {r["id"] for r in owned}
    dismiss_urls = [
        (f"{reviews_base}/{r['id']}/dismissals", r.get("commit_id"))
        for r in owned
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED")
    ]
    replied = {
        c["in_reply_to_id"]
        for c in comments
        if c.get("in_reply_to_id") and (c.get("user") or {}).get("login") != bot_username
    }
    stale = [
        f"{GITHUB_API_URL}/repos/{event.repository}/pulls/comments/{c['id']}"
        for c in comments
        if c.get("pull_request_review_id") in owned_ids and c.get("id") not in replied
    ]
    return history, dismiss_urls, stale


def post_review_summary(
    event: Action, review_data: dict, review_number: int = 1, same_head_dismiss: list[tuple[str, str]] | tuple = ()
) -> None:
    """Post overall review summary and inline comments as a single PR review, superseding prior same-head reviews."""
    pr_number = event.pr["number"]
    commit_sha = review_data["head_sha"]
    live_head = event.get_pr_head_sha()
    if head_moved := live_head != commit_sha:
        print(f"PR head moved during review; anchoring findings to reviewed commit {commit_sha[:7]}")

    comments = review_data.get("comments", [])
    summary = review_data.get("summary") or ""
    errored = ERROR_MARKER in summary

    # Don't approve fork/self PRs, errors, oversized files, moved head, empty/truncated diffs, or any review comments
    pr_author = (event.pr.get("user") or {}).get("login")
    block_approve = (
        ((event.pr.get("head") or {}).get("repo") or {}).get("full_name") != event.repository
        or (bool(pr_author) and pr_author == event.get_username())
        or not summary
        or errored
        or review_data.get("oversized_added_files", []) != []  # non-empty or None (unverified)
        or getattr(event, "_diff_incomplete", False) is True
        or head_moved
        or not review_data.get("diff_files")
        or bool(comments)
        or review_data.get("comments_before_filtering", 0) > 0
        or review_data.get("diff_truncated")
    )
    event_type = "COMMENT" if block_approve else "APPROVE"

    def _dismiss_same_head() -> None:
        for durl, commit_id in same_head_dismiss:
            if not errored or not live_head or commit_id != live_head:  # dismiss if review succeeded or head moved
                event.put(durl, json={"message": "Superseded by new review"}, hard=True)

    # Dismiss prior same-head approvals before POST when the new review cannot approve, so a failed POST cannot keep one
    if block_approve:
        _dismiss_same_head()

    title = REVIEW_MARKER if review_number < 2 else f"{REVIEW_MARKER} {review_number}"  # first review carries no number
    body = f"{title}\n\n{ACTIONS_CREDIT}\n\n{summary[:8000]}\n\n"

    # Log the same findings in the body, which survives the next review deleting the inline comments.
    findings, review_comments = [], []
    for c in comments:
        path, line, sev, side = c["file"], c["line"], c.get("severity") or "SUGGESTION", c.get("side", "RIGHT")
        label, msg = f"{EMOJI_MAP.get(sev, '💭')} **{sev}**", (c.get("message") or "")[:3000]
        findings.append(f"- {label} `{path}:{line}` {msg.strip()}")
        comment_body = f"{label}: {msg}"
        start_line = c.get("start_line")
        is_range = bool(start_line and start_line < line)
        if (
            (suggestion := (c.get("suggestion") or "").rstrip("\r\n"))
            and len(suggestion) <= 3000
            and "```" not in suggestion
        ):
            side_lines = review_data.get("diff_files", {}).get(path, {}).get(side, {})
            orig = side_lines.get(start_line if is_range else line)
            if orig:
                indent = orig[: len(orig) - len(orig.lstrip())]
                if "\n" not in suggestion and not is_range:
                    suggestion = indent + suggestion.strip()
                elif not suggestion[0].isspace():
                    suggestion = "\n".join(indent + s if s.strip() else s for s in suggestion.splitlines())
            orig_block = (
                "\n".join(side_lines[ln] for ln in range(start_line, line + 1))
                if is_range and all(ln in side_lines for ln in range(start_line, line + 1))
                else (None if is_range else orig)
            )
            if suggestion != orig_block:
                comment_body += f"\n\n**Suggested change:**\n```suggestion\n{suggestion}\n```"
        rc = {"path": path, "line": line, "body": comment_body, "side": side}
        if is_range:
            rc.update(start_line=start_line, start_side=side)
        review_comments.append(rc)

    posted_summary = f"💬 Posted {len(comments)} inline comment{'s' if len(comments) != 1 else ''}"
    if findings:
        body += f"<details><summary>{posted_summary}</summary>\n\n" + "\n".join(findings) + "\n</details>\n"

    if review_data.get("diff_truncated"):
        body += "\n⚠️ **Large PR**: Review focused on critical issues. Some details may not be covered.\n"

    body += format_skipped_files_dropdown(review_data.get("skipped_files", []))

    # Submit review with inline comments
    url = f"{GITHUB_API_URL}/repos/{event.repository}/pulls/{pr_number}/reviews"
    payload = {"commit_id": commit_sha, "body": body.strip(), "event": event_type}
    if review_comments:
        # One anchor GitHub cannot resolve rejects the whole review; the body logs every finding, so post it alone
        response = event.post(url, json={**payload, "comments": review_comments}, expected_status=[200, 422], hard=True)
        if response.status_code != 422:
            return
        print("GitHub rejected the inline comments; posting the review body alone")
        payload["body"] = payload["body"].replace(
            posted_summary,
            f"💬 {len(comments)} review finding{'s' if len(comments) != 1 else ''} (inline anchors rejected by GitHub)",
            1,
        )
    event.post(url, json=payload, hard=True)
    if not block_approve:
        _dismiss_same_head()


def run_review(event: Action, pr_title: str | None = None, pr_description: str | None = None) -> None:
    """Generate and publish the next numbered review of the PR head, then supersede prior valid reviews."""
    diff = event.get_pr_diff()
    if event.pr.get("state") and event.pr.get("state") != "open":
        print(f"Skipping: PR state is {event.pr.get('state')}")
        return
    head_sha = event.pr["head"]["sha"]
    title = event.pr.get("title") or "" if pr_title is None else pr_title
    description = event.pr.get("body") or "" if pr_description is None else pr_description
    history, dismiss_urls, stale_comments = clear_previous_review(event)
    # Dismiss prior decisions for older commits upfront so an exception during review cannot retain a stale approval
    same_head_dismiss = []
    for url, commit_id in dismiss_urls:
        if commit_id != head_sha:
            event.put(url, json={"message": "Superseded by new review"}, hard=True)
        else:
            same_head_dismiss.append((url, commit_id))
    review = generate_pr_review(event.repository, diff, title, description, event, head_sha, history)
    review_number = history.get("total_reviews", len(history["reviews"])) + 1
    post_review_summary(event, review, review_number=review_number, same_head_dismiss=same_head_dismiss)
    if ERROR_MARKER not in (review.get("summary") or ""):  # keep prior inline comments if this run errored
        for url in stale_comments:  # 404: already deleted by a person or run
            event.delete(url, expected_status=[200, 204, 404], hard=True)
    print("PR review completed")


def main(*args, **kwargs):
    """Main entry point for PR review action."""
    event = Action(*args, **kwargs)
    if event.should_skip_llm():
        return

    # Handle review requests (both pull_request and pull_request_target, ignoring team requests)
    if (
        event.event_name in {"pull_request", "pull_request_target"}
        and event.event_data.get("action") == "review_requested"
    ):
        reviewer = os.getenv("GITHUB_USERNAME") or os.getenv("INPUTS_GITHUB_USERNAME") or event.get_username()
        requested = (event.event_data.get("requested_reviewer") or {}).get("login")
        if not reviewer or not requested or requested.casefold() != reviewer.casefold():
            return
        print(f"Review requested from {reviewer}")

    if not event.pr or event.pr.get("state") != "open":
        print(f"Skipping: PR state is {event.pr.get('state') if event.pr else 'None'}")
        return

    # Skip self-authored or bot PRs unless manually review_requested
    if event.event_data.get("action") != "review_requested" and event.should_skip_pr_author():
        return

    print(f"Starting PR review for #{event.pr['number']}")
    run_review(event)


if __name__ == "__main__":
    main()
