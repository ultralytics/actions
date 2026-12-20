# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import json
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
    parse_diff_path,
    remove_html_comments,
    sanitize_ai_text,
    should_skip_file,
)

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


def _split_lines(text: str) -> list[str]:
    """Split text on LF/CRLF only so line numbers match Git diff counters."""
    lines = text.replace("\r\n", "\n").split("\n")
    return lines[:-1] if lines and lines[-1] == "" else lines


def _match_glob(path: str, pattern: str | None) -> bool:
    """Match a repo-relative path against a glob, supporting `**/` for zero or more directories."""
    if not pattern:
        return True
    pat = pattern[2:] if pattern.startswith("./") else pattern
    if pat.endswith("/"):
        pat += "*"
    candidates = [pat]
    while "**/" in candidates[-1]:
        candidates.append(candidates[-1].replace("**/", "", 1))
    if pat.count("**/") > 1:
        candidates.append(pat[::-1].replace("/**", "", 1)[::-1])
    return any(fnmatch(path, c) for c in candidates)


def _head_blobs(event: Action | None, head_sha: str | None, local_checkout: bool) -> tuple[dict[str, int], bool]:
    """Return `({path: size}, truncated)` for every blob at `head_sha` from local Git objects or the GitHub tree API."""
    if local_checkout:
        result = subprocess.run(
            ["git", "ls-tree", "-rlz", head_sha], capture_output=True, text=True, errors="ignore", check=True
        )
        blobs = {}
        for entry in result.stdout.split("\0"):
            meta, _, path = entry.partition("\t")
            if path and meta.split()[1] == "blob":
                blobs[path] = int(meta.split()[-1])
        return blobs, False
    response = event.get(f"{GITHUB_API_URL}/repos/{event.repository}/git/trees/{head_sha}?recursive=1")
    if response.status_code != 200:
        raise RuntimeError(f"list_files failed: HTTP {response.status_code}")
    payload = response.json()
    blobs = {t["path"]: t.get("size") or 0 for t in payload.get("tree", []) if t.get("type") == "blob"}
    return blobs, bool(payload.get("truncated"))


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
    for review in reviews:
        body = re.sub(rf"{re.escape(REVIEW_MARKER)} *\d*", "", review.get("body") or "").replace(ACTIONS_CREDIT, "")
        if ERROR_MARKER in body:  # failed reviews carry tracebacks, not findings
            continue
        prior.append(
            {
                "number": len(prior) + 1,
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
            others.append(f"- review ({review.get('state') or 'COMMENTED'}) @{login or 'ghost'} ({assoc}): {body}")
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
            others.append(f"{entry}: {body}")
    return {"reviews": prior, "replies": replies, "others": others}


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
    review_clip = min(clip, remaining) if (clip and remaining) else (clip or remaining)
    rendered = [f"### Review {r['number']} (commit {r['commit']})\n{_clip(r['body'], review_clip)}" for r in shown]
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
    for line in _split_lines(augmented_diff):
        if line.startswith("diff --git"):
            current_file = parse_diff_path(line)
            if current_file:
                chunks[current_file] = []
        if current_file:
            chunks[current_file].append(line)
    return chunks


def _find_oversized_added_files(
    diff_files: dict,
    diff_chunks: dict[str, list[str]],
    skipped_files: list[str],
    event: Action | None,
    head_sha: str | None,
    local_checkout: bool,
    blob_cache: list | None = None,
    limit: int = 1_000_000,
) -> list[tuple[str, int]]:
    """Return newly added files larger than `limit` bytes as `(path, size)` pairs."""
    oversized = {}
    for path, sides in diff_files.items():
        if any(line.startswith("new file mode") for line in diff_chunks.get(path, ())[:4]):
            size = sum(len(text.encode()) + 1 for text in sides["RIGHT"].values())
            if size > limit:
                oversized[path] = size
    added_binaries = {
        path
        for path, lines in diff_chunks.items()
        if path not in diff_files and any(line.startswith("new file mode") for line in lines[:4])
    }
    candidates = list(dict.fromkeys([*skipped_files, *sorted(added_binaries)]))
    if not candidates or not head_sha or (not local_checkout and not event):
        return sorted(oversized.items())

    try:
        blobs, truncated = _head_blobs(event, head_sha, local_checkout)
        if blob_cache is not None:
            blob_cache.append((blobs, truncated))
        sizes = {p: blobs[p] for p in candidates if p in blobs}
        if truncated and event:  # recursive tree API omits entries past 100k; check missing candidates directly
            for p in candidates:
                if p in sizes:
                    continue
                r = event.get(
                    f"{GITHUB_API_URL}/repos/{event.repository}/contents/{quote(p)}?ref={head_sha}",
                    expected_status=[200, 403, 404],
                )
                if r.status_code == 200 and isinstance(meta := r.json(), dict):
                    sizes[p] = meta.get("size") or 0
                elif r.status_code == 403 and "too_large" in (r.text or ""):
                    sizes[p] = limit + 1
        large = {p: sz for p, sz in sizes.items() if sz > limit}
        if (skipped_large := [p for p in large if p not in added_binaries]) and (
            base_sha := ((event.pr or {}).get("base") or {}).get("sha") if event else None
        ):
            try:
                base_blobs, base_truncated = _head_blobs(
                    event, base_sha, local_checkout and _verified_local_checkout(base_sha)
                )
                for p in skipped_large:
                    if p in base_blobs:
                        large.pop(p, None)
                    elif base_truncated and event:
                        r = event.get(
                            f"{GITHUB_API_URL}/repos/{event.repository}/contents/{quote(p)}?ref={base_sha}",
                            expected_status=[200, 403, 404],
                        )
                        if r.status_code == 200 or (r.status_code == 403 and "too_large" in (r.text or "")):
                            large.pop(p, None)
            except Exception:
                pass
        oversized.update(large)
    except Exception:
        pass
    return sorted(oversized.items())


def build_review_agent_tools(
    diff_files: dict | None = None,
    augmented_diff: str = "",
    event: Action = None,
    head_sha: str | None = None,
    local_checkout: bool = False,
    review_history: dict | None = None,
    skipped_files: list[str] | None = None,
    blob_cache: list | None = None,
) -> tuple[list[dict], dict]:
    """Build read-only tools for the review commit, using local Git objects when available."""
    diff_files = diff_files or {}
    review_history = review_history or {}
    diff_chunks = _split_augmented_diff_by_file(augmented_diff)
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
        lines = _split_lines(text)
        start = max(1, int(start_line or 1))
        end = min(len(lines), int(end_line or len(lines)), start + MAX_TOOL_FILE_LINES - 1)
        if end < start:
            return f"{path} has no lines in requested range {start}-{end}."
        numbered = "\n".join(f"{i:>5}: {lines[i - 1]}" for i in range(start, end + 1))
        suffix = f" (of {len(lines)} lines)" if end < len(lines) else ""
        return _clip_tool_output(f"{path}:{start}-{end}{suffix}\n{numbered}")

    def list_files(path_glob=None) -> str:
        """List files at the PR head matching an optional glob."""
        if not local_checkout and not (event and head_sha):
            return "list_files is unavailable: no PR head to list from."
        entries, truncated = _reviewable_blobs(path_glob)
        files = sorted(path for path, _ in entries)
        if not files:
            return "No matching files found."
        result = "\n".join(files[:300])
        if len(files) > 300:
            result += f"\n... (showing 300 of {len(files)} files; pass path_glob to narrow)"
        elif truncated:
            result += "\n... (repository tree truncated by GitHub API)"
        return _clip_tool_output(result)

    def search_repo(query: str, path_glob=None) -> str:
        """Search committed repository text for agent review context."""
        if not query:
            return "query is required."
        entries, _ = _reviewable_blobs(path_glob)
        files = [path for path, size in entries if size <= 500_000]
        matches = []
        for start in range(0, len(files), 1000):
            with subprocess.Popen(
                ["git", "--literal-pathspecs", "grep", "-nIzFe", query, head_sha, "--", *files[start : start + 1000]],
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
        rows = []
        for path in sorted(diff_files):
            if not _match_glob(path, path_glob):
                continue
            sides = diff_files[path]
            rows.append(f"{path} (+{len(sides['RIGHT'])}/-{len(sides['LEFT'])})")
        skipped_set = set(skipped_files or [])
        rows.extend(f"{path} (diff omitted)" for path in skipped_files or [] if _match_glob(path, path_glob))
        rows.extend(
            f"{path} (rename/mode/binary change)"
            for path in sorted(diff_chunks)
            if path not in diff_files and path not in skipped_set and _match_glob(path, path_glob)
        )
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
            disc_entries = discussion[0] if discussion else []
        disc_section = ""
        if disc_entries:
            kept, dropped = _fit(disc_entries, MAX_TOOL_OUTPUT_CHARS // 4)
            note = f" ({dropped} older comment(s) omitted for length)" if dropped else ""
            disc_section = f"### PR discussion comments{note}\n" + "\n".join(kept)
        history_budget = MAX_TOOL_OUTPUT_CHARS - (len(disc_section) + 2 if disc_section else 0)
        parts = [p for p in (_format_review_history(review_history, budget=history_budget), disc_section) if p]
        return _clip_tool_output("\n\n".join(parts))

    tools = [
        {"type": "web_search"},
        {
            "type": "function",
            "name": "list_changed_files",
            "description": (
                "List changed paths, including files with omitted diffs. Use this when the PR has many "
                "files or the initial diff is truncated so every changed file can be considered."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path_glob": {"type": ["string", "null"], "description": "Optional changed-file glob, or null."},
                },
                "required": ["path_glob"],
                "additionalProperties": False,
            },
            "strict": True,
        },
        {
            "type": "function",
            "name": "read_diff",
            "description": (
                "Read the line-numbered augmented diff for one changed file. Use this to inspect changed hunks that "
                "were not included in the initial prompt or to recover exact R/L line numbers for inline comments."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Changed file path from list_changed_files."},
                    "start_line": {"type": ["integer", "null"], "description": "1-based diff output line, or null."},
                    "end_line": {"type": ["integer", "null"], "description": "1-based diff output line, or null."},
                },
                "required": ["path", "start_line", "end_line"],
                "additionalProperties": False,
            },
            "strict": True,
        },
        {
            "type": "function",
            "name": "read_pr_conversation",
            "description": (
                "Read every earlier review of this PR in full - their summaries, inline findings, and the replies "
                "to them - plus the PR discussion comments. Use this before repeating, contradicting, or "
                "reversing an earlier finding, and whenever the PRIOR REVIEWS excerpt in the prompt is truncated."
            ),
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            "strict": True,
        },
        {
            "type": "function",
            "name": "read_file",
            "description": (
                "Read a bounded line range from a repository file at the PR head, including unchanged files such as "
                "pyproject.toml, tests, configs, and shared helpers. Use this to verify changed code or nearby "
                "definitions before making a review finding."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Repository-relative file path."},
                    "start_line": {"type": ["integer", "null"], "description": "1-based first line, or null."},
                    "end_line": {"type": ["integer", "null"], "description": "1-based last line, or null."},
                },
                "required": ["path", "start_line", "end_line"],
                "additionalProperties": False,
            },
            "strict": True,
        },
        {
            "type": "function",
            "name": "search_repo",
            "description": (
                "Search the checked-out repository. Use focused literal strings to find related "
                "definitions, dependencies, tests, config, or prior patterns before deciding whether a diff hunk is "
                "wrong."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Literal string to search for."},
                    "path_glob": {"type": ["string", "null"], "description": "Optional glob, or null."},
                },
                "required": ["query", "path_glob"],
                "additionalProperties": False,
            },
            "strict": True,
        },
        {
            "type": "function",
            "name": "list_files",
            "description": "List repository files matching an optional glob when you need to locate related files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path_glob": {"type": ["string", "null"], "description": "Optional glob, or null."},
                },
                "required": ["path_glob"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    ]
    handlers = {
        "list_changed_files": list_changed_files,
        "read_diff": read_diff,
        "read_file": read_file,
        "read_pr_conversation": read_pr_conversation,
        "search_repo": search_repo,
        "list_files": list_files,
    }
    if not local_checkout:  # repo text search needs a checkout of the PR head; drop it instead of returning empty
        tools = [t for t in tools if t.get("name") != "search_repo"]
        del handlers["search_repo"]
    if not (review_history.get("reviews") or review_history.get("others") or review_history.get("replies")):
        tools = [t for t in tools if t.get("name") != "read_pr_conversation"]
        del handlers["read_pr_conversation"]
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
        except (ValueError, OverflowError, RuntimeError, subprocess.SubprocessError) as e:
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
    blob_cache = []
    oversized_added_files = _find_oversized_added_files(
        diff_files,
        _split_augmented_diff_by_file(augmented_diff),
        skipped_files,
        event,
        head_sha,
        local_checkout,
        blob_cache,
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
    if diff_truncated:
        cut = augmented_diff.rfind("\n", 0, diff_budget)
        diff_excerpt = (
            augmented_diff[: cut if cut > 0 else diff_budget]
            + "\n... (diff truncated; use list_changed_files and read_diff for remaining files)"
        )
    else:
        diff_excerpt = augmented_diff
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
        continuity_section = (
            f"CONTINUITY - you already reviewed this PR {len(prior_reviews)} time(s), this is review "
            f"{len(prior_reviews) + 1}:\n"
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
    )
    large_note = (
        "\nLarge PR: the diff below is truncated. "
        "Use list_changed_files and read_diff to inspect changed files not shown in the initial prompt."
        if diff_truncated
        else ""
    )

    messages = [
        {"role": "system", "content": content},
        {
            "role": "user",
            "content": (
                f"Review this PR in https://github.com/{repository}:\n\n"
                f"TITLE:\n{pr_title}\n\n"
                f"BODY:\n{remove_html_comments(pr_description or '')[:8000]}\n\n"
                f"{stats_line}{large_note}{oversized_note}\n\n"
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
        schema = {
            "type": "object",
            "properties": {
                "comments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string"},
                            "line": {"type": "integer"},
                            "side": {"type": "string", "enum": ["LEFT", "RIGHT"]},
                            "severity": {"type": "string", "enum": ["CRITICAL", "HIGH", "MEDIUM", "LOW", "SUGGESTION"]},
                            "message": {"type": "string"},
                            "start_line": {"type": ["integer", "null"]},
                            "suggestion": {"type": ["string", "null"]},
                        },
                        "required": ["file", "line", "side", "severity", "message", "start_line", "suggestion"],
                        "additionalProperties": False,
                    },
                },
                "summary": {"type": "string"},
            },
            "required": ["comments", "summary"],
            "additionalProperties": False,
        }

        tools, tool_handlers = build_review_agent_tools(
            diff_files, augmented_diff, event, head_sha, local_checkout, review_history, skipped_files, blob_cache
        )
        response = get_agent_response(
            messages,
            text_format={"format": {"type": "json_schema", "name": "pr_review", "strict": True, "schema": schema}},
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

        # Count comments BEFORE filtering (for COMMENT vs APPROVE decision)
        comments_before_filtering = len(response.get("comments", []))
        print(f"AI generated {comments_before_filtering} comments")

        # Validate, filter, and deduplicate comments
        unique_comments = {}
        for c in response.get("comments", []):
            file_path, line_num = c.get("file") or "", c.get("line", 0)
            if file_path.startswith("./"):
                file_path = file_path[2:]
                c["file"] = file_path
            start_line = c.get("start_line")
            side = (c.get("side") or "RIGHT").upper()  # Default to RIGHT (added lines)

            # Validate line numbers are in diff (check appropriate side)
            if file_path not in diff_files:
                print(f"Filtered out {file_path}:{line_num} (file not in diff)")
                continue

            side_map = diff_files[file_path].get(side, {})
            hunk_map = diff_files[file_path].get("_HUNK", {}).get(side, {})

            if line_num not in side_map:
                available = {s: list(diff_files[file_path][s].keys())[:10] for s in ["RIGHT", "LEFT"]}
                print(f"Filtered out {file_path}:{line_num} (side={side}, available: {available})")
                continue

            # GitHub rejects suggestions on removed lines
            if side == "LEFT" and c.get("suggestion"):
                print(f"Dropping suggestion for {file_path}:{line_num} - LEFT side doesn't support suggestions")
                c.pop("suggestion", None)

            # Enforce same-hunk multi-line selection; drop suggestion if combined with start_line (single-line only)
            if start_line:
                if c.get("suggestion"):
                    print(f"Dropping suggestion and start_line for {file_path}:{line_num} - single-line fixes only")
                    c.pop("suggestion", None)
                    c.pop("start_line", None)
                elif start_line >= line_num:
                    print(f"Invalid start_line {start_line} >= line {line_num} for {file_path}, dropping start_line")
                    c.pop("start_line", None)
                elif start_line not in side_map:
                    print(f"start_line {start_line} not in diff for {file_path}, dropping start_line")
                    c.pop("start_line", None)
                elif hunk_map.get(start_line) != hunk_map.get(line_num):
                    print(
                        f"start_line {start_line} not in same hunk as line {line_num} for {file_path}, dropping start_line"
                    )
                    c.pop("start_line", None)

            # Deduplicate by line number and side, keeping the higher-severity finding
            key = f"{file_path}:{side}:{line_num}"
            if key not in unique_comments or SEVERITY_RANK.get(c.get("severity"), 5) < SEVERITY_RANK.get(
                unique_comments[key].get("severity"), 5
            ):
                unique_comments[key] = c
            else:
                print(f"⚠️  AI duplicate for {key}: {c.get('severity')} - {(c.get('message') or '')[:60]}...")

        filtered_comments = list(unique_comments.values())
        filtered_comments.sort(
            key=lambda c: (
                SEVERITY_RANK.get(c.get("severity"), 5),
                c.get("file") or "",
                c.get("line", 0),
            )
        )
        if len(filtered_comments) > MAX_REVIEW_COMMENTS:
            print(f"Trimming comments from {len(filtered_comments)} to {MAX_REVIEW_COMMENTS}")
            filtered_comments = filtered_comments[:MAX_REVIEW_COMMENTS]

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
        print(f"Valid comments after filtering: {len(response['comments'])}")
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


def clear_previous_review(event: Action) -> tuple[dict, list[str], list[str]]:
    """Capture prior bot reviews and return `(history, dismiss_urls, stale_comment_urls)` without mutating yet."""
    pr_number, bot_username = event.pr.get("number"), event.get_username()
    reviews_base = f"{GITHUB_API_URL}/repos/{event.repository}/pulls/{pr_number}/reviews"
    reviews = event.paginate(reviews_base, hard=True)
    owned = [
        review
        for review in reviews
        if bot_username
        and (review.get("user") or {}).get("login") == bot_username
        and REVIEW_MARKER in (review.get("body") or "")
    ]
    other_reviews = [r for r in reviews if r not in owned]
    comments_base = f"{GITHUB_API_URL}/repos/{event.repository}/pulls/{pr_number}/comments"
    comments = event.paginate(comments_base, hard=True)
    history = _build_review_history(owned, comments, bot_username, other_reviews)

    owned_reviews = {review["id"] for review in owned}
    dismiss_urls = [
        f"{reviews_base}/{review['id']}/dismissals"
        for review in owned
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED")
    ]
    replied_ids = {
        comment.get("in_reply_to_id")
        for comment in comments
        if comment.get("in_reply_to_id") and (comment.get("user") or {}).get("login") != bot_username
    }
    stale = [
        f"{GITHUB_API_URL}/repos/{event.repository}/pulls/comments/{comment['id']}"
        for comment in comments
        if comment.get("pull_request_review_id") in owned_reviews and comment.get("id") not in replied_ids
    ]
    return history, dismiss_urls, stale


def post_review_summary(event: Action, review_data: dict, review_number: int = 1) -> None:
    """Post overall review summary and inline comments as a single PR review."""
    pr_number = event.pr["number"]
    commit_sha = review_data["head_sha"]
    if head_moved := event.get_pr_head_sha() != commit_sha:
        print(f"PR head moved during review; anchoring findings to reviewed commit {commit_sha[:7]}")

    comments = review_data.get("comments", [])
    summary = review_data.get("summary") or ""

    # Don't approve a fork or self-authored PR, or if error, oversized files, head moved, comments, or issues exist
    is_fork = ((event.pr.get("head") or {}).get("repo") or {}).get("full_name") != event.repository
    pr_author = (event.pr.get("user") or {}).get("login")
    is_self_pr = bool(pr_author) and pr_author == event.get_username()
    has_error = not summary or ERROR_MARKER in summary
    has_evidence = bool(review_data.get("diff_files"))
    has_inline_comments = review_data.get("comments_before_filtering", 0) > 0
    has_issues = any(c.get("severity") not in ["LOW", "SUGGESTION", None] for c in comments)
    has_oversized = bool(review_data.get("oversized_added_files"))
    event_type = (
        "COMMENT"
        if (
            is_fork
            or is_self_pr
            or has_error
            or has_oversized
            or head_moved
            or not has_evidence
            or has_inline_comments
            or has_issues
            or review_data.get("diff_truncated")
        )
        else "APPROVE"
    )

    title = REVIEW_MARKER if review_number < 2 else f"{REVIEW_MARKER} {review_number}"  # first review carries no number
    body = f"{title}\n\n{ACTIONS_CREDIT}\n\n{summary[:8000]}\n\n"

    # Log the same findings in the body, which survives the next review deleting the inline comments.
    findings, review_comments = [], []
    for comment in comments:
        file_path, line = comment["file"], comment["line"]
        severity = comment.get("severity") or "SUGGESTION"
        side = comment.get("side", "RIGHT")
        label = f"{EMOJI_MAP.get(severity, '💭')} **{severity}**"
        message = (comment.get("message") or "")[:3000]
        findings.append(f"- {label} `{file_path}:{line}` {message.strip()}")
        comment_body = f"{label}: {message}"

        if (suggestion := comment.get("suggestion")) and len(suggestion) <= 3000 and "```" not in suggestion:
            original_line = review_data.get("diff_files", {}).get(file_path, {}).get(side, {}).get(line)
            if original_line and not suggestion[0].isspace():
                indent = original_line[: len(original_line) - len(original_line.lstrip())]
                suggestion = "\n".join(indent + s if s.strip() else s for s in suggestion.splitlines())
            if suggestion != original_line:
                comment_body += f"\n\n**Suggested change:**\n```suggestion\n{suggestion}\n```"

        # Build comment with optional start_line for multi-line context
        review_comment = {"path": file_path, "line": line, "body": comment_body, "side": side}
        if (start_line := comment.get("start_line")) and start_line < line:
            review_comment["start_line"] = start_line
            review_comment["start_side"] = side

        review_comments.append(review_comment)

    posted_summary = f"💬 Posted {len(comments)} inline comment{'s' if len(comments) != 1 else ''}"
    fallback_summary = (
        f"💬 {len(comments)} review finding{'s' if len(comments) != 1 else ''} (inline anchors rejected by GitHub)"
    )
    if findings:
        logged = "\n".join(findings)
        body += f"<details><summary>{posted_summary}</summary>\n\n{logged}\n</details>\n"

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
        payload["body"] = payload["body"].replace(posted_summary, fallback_summary, 1)
    event.post(url, json=payload, hard=True)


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
    review = generate_pr_review(event.repository, diff, title, description, event, head_sha, history)
    post_review_summary(event, review, review_number=len(history["reviews"]) + 1)
    if ERROR_MARKER not in (review.get("summary") or ""):  # keep prior valid approvals/comments if this run errored
        for url in dismiss_urls:
            event.put(url, json={"message": "Superseded by new review"}, hard=True)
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
        bot_username = event.get_username()
        if not bot_username or (event.event_data.get("requested_reviewer") or {}).get("login") != bot_username:
            return
        print(f"Review requested from {bot_username}")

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
