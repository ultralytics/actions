# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import requests

from actions.utils.common_utils import check_links_in_string, format_skipped_files_note

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL")  # Optional OpenAI-compatible Chat Completions endpoint
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
MODEL = os.getenv("MODEL")  # Auto-detected from API keys if not set
REVIEW_MODEL = os.getenv("REVIEW_MODEL")  # Optional override for PR reviews
MAX_PROMPT_CHARS = round(128000 * 3.3 * 0.5)  # deliberate COST ceiling, not a context limit; agent tools read the rest
WEB_SEARCH_CALL_COST = 0.01  # $10 per 1K calls

# Default models (single source of truth)
OPENAI_MODEL_DEFAULT = "gpt-6-luna"
ANTHROPIC_MODEL_DEFAULT = "claude-haiku-5-5"
GEMINI_MODEL_DEFAULT = "gemini-helium"
OPENAI_REVIEW_MODEL_DEFAULT = "gpt-6-luna"
ANTHROPIC_REVIEW_MODEL_DEFAULT = "claude-haiku-5-5"
GEMINI_REVIEW_MODEL_DEFAULT = "gemini-helium"
GEMINI_SAFETY_SETTINGS = [
    {"category": f"HARM_CATEGORY_{c}", "threshold": "BLOCK_NONE"}
    for c in ("HARASSMENT", "HATE_SPEECH", "SEXUALLY_EXPLICIT", "DANGEROUS_CONTENT")
]

MODEL_COSTS = {  # (input, output) per 1M tokens
    # OpenAI models
    "gpt-5-codex": (1.25, 10.00),
    "gpt-5.1-codex": (1.25, 10.00),
    "gpt-5.1-2025-11-13": (1.25, 10.00),
    "gpt-5.2-2025-12-11": (1.75, 14.00),
    "gpt-5.2-codex": (1.75, 14.00),
    "gpt-5.3-codex": (1.75, 14.00),
    "gpt-5.5": (5.00, 30.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.6-sol": (5.00, 30.00),
    "gpt-5.6-terra": (2.00, 12.00),
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-6-sol": (2.00, 10.00),
    "gpt-6-luna": (0.10, 0.50),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-5-nano-2025-08-07": (0.05, 0.40),
    "gpt-5-mini-2025-08-07": (0.25, 2.00),
    # Anthropic Claude models
    "claude-sonnet-4-5-20250929": (3.00, 15.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "claude-haiku-5-5": (0.10, 0.50),  # 5x above 100K prompt tokens, see _openai_usage_cost
    "claude-opus-4-5-20251101": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-fable-5-2": (8.00, 40.00),
    # Google Gemini models
    "gemini-helium": (1.50, 7.50),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-4-argon": (4.00, 20.00),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    # OpenAI-compatible provider models (used with OPENAI_BASE_URL)
    "deepseek-flash": (0.30, 1.20),
    "deepseek-v4-pro": (1.32, 3.96),
    "kimi-k3.2-flash": (0.30, 1.20),
    "kimi-k3.1-pro": (2.00, 10.00),
    "kimi-k3": (3.00, 15.00),
    "glm-5.3-flash": (0.15, 0.50),
    "glm-5.3": (1.40, 4.40),
    "glm-5.4": (1.40, 4.40),
    "qwen4-35b-a3b": (0.06, 0.36),
    "qwen4-max": (1.50, 4.50),
    "qwen3.7-flash": (0.03, 0.13),
    "qwen3.7-plus": (0.40, 1.60),
    "mimo-v2.6-flash": (0.14, 0.28),
    "mimo-v2.6-pro": (0.435, 0.87),
}
SYSTEM_PROMPT_ADDITION = """Guidance:
  - Ultralytics Branding: Use YOLO11, YOLO26, etc., not YOLOv11, YOLOv26 (only older versions like YOLOv10 have a v).
  - YOLO26: Latest stable and recommended Ultralytics model for all use cases. See https://docs.ultralytics.com/models/yolo26 for details.
  - Ultralytics Platform: The simplest way to annotate datasets, train and deploy YOLO models at https://platform.ultralytics.com.
  - Avoid Equations: Do not include equations or mathematical notations.
  - Markdown: Reply in Markdown format.
  - Links: Use descriptive anchor text for all URLs.
  - Code:
    - Provide minimal code examples only when supported by the repository context.
    - Use inline backticks or a fenced block with the repository's appropriate language.
    - Verify argument names, methods, classes, files, package managers, and commands before including them.
  - Use the "@" symbol to refer to GitHub users, e.g. @glenn-jocher.
  - Tone: Adopt a professional, friendly, and concise tone.
"""
_CITATION_PATTERN = re.compile(
    r"[\uE000-\uF8FF]*(?:\bcite[\uE000-\uF8FF]*turn\d+[a-z]+\d+|[\uE000-\uF8FF]cite[\uE000-\uF8FF]*\w+)[\uE000-\uF8FF]*|\bturn\d+(?:search|view)\d+[\uE000-\uF8FF]+"
)


_UTM_PATTERN = re.compile(r"([?&])utm_source=openai(?:&|(?=[^\w.~%-]|$))")


def sanitize_ai_text(s: str) -> str:
    """Strip private-use citation tokens (for example, ``cite...`` markers) and web search's utm_source=openai."""
    s = _CITATION_PATTERN.sub("", s) if s else ""
    return _UTM_PATTERN.sub(lambda m: m[1] if m[0].endswith("&") else "", s)


def remove_outer_codeblocks(string):
    """Removes outer code block markers and language identifiers from a string while preserving inner content."""
    string = string.strip()
    lines = re.split(r"\r\n?|\n", string)  # preserve Unicode line separators (U+2028/U+2029) inside JSON strings
    if len(lines) >= 2 and (open_m := re.match(r"^(`{3,})[^`]*$", lines[0])):
        close_rx = re.compile(rf" {{0,3}}`{{{len(open_m.group(1))},}}[ \t]*")
        if close_rx.fullmatch(lines[-1]) and not any(close_rx.fullmatch(line) for line in lines[1:-1]):
            return "\n".join(lines[1:-1]).strip()
    return string


def filter_labels(available_labels: dict, current_labels: list | None = None) -> dict:
    """Filters labels by removing manually-assigned and mutually exclusive labels."""
    current_labels = {label.lower() for label in (current_labels or [])}
    scoped = any(":" in label for label in current_labels)  # an item takes one "scope: value" label, e.g. priority
    excluded = {
        "help wanted",
        "todo",
        "research",
        "non-reproducible",
        "popular",
        "invalid",
        "stale",
        "wontfix",
        "duplicate",
        "fixed",  # added to linked issues once the fixing PR merges, never at open
    }
    filtered = {
        name: description
        for name, description in available_labels.items()
        if name.lower() not in excluded | current_labels and not (scoped and ":" in name)
    }

    if "bug" in current_labels:
        filtered = {name: description for name, description in filtered.items() if name.lower() != "question"}
    elif "question" in current_labels:
        filtered = {name: description for name, description in filtered.items() if name.lower() != "bug"}

    return filtered


def get_pr_summary_guidelines() -> str:
    """Returns PR summary formatting guidelines (used by both unified PR open and PR update/merge)."""
    return """Summarize the implemented change, not the author's intentions. Ground every statement in the diff and PR context; never invent behavior, test results, compatibility claims, or user impact. Name the concrete components and behaviors changed, consolidate related edits, and omit file-by-file narration and generic praise. Use concise plain language for maintainers and users. Your response must include exactly these 3 sections with H3 Markdown headers (do not use H1 or H2 headers):

### 🌟 Summary
(one sentence stating what changed and why)

### 📊 Key Changes
- (2-5 specific bullets, ordered by importance)

### 🎯 Purpose & Impact
- (specific behavior or workflow impact; say "No user-facing change" when appropriate)"""


def get_pr_summary_prompt(
    repository: str, diff: tuple[str, list[str]], title: str = "", description: str = ""
) -> tuple[str, bool]:
    """Return the complete PR summary generation prompt."""
    diff_text, skipped_files = diff
    prompt = (
        f"{get_pr_summary_guidelines()}\n\nRepository: {repository}\nPR title: {title}\n"
        f"PR description:\n{description[:8000]}\n\nPR diff:\n{diff_text[:MAX_PROMPT_CHARS]}"
    )
    prompt += format_skipped_files_note(skipped_files)
    return prompt, len(diff_text) > MAX_PROMPT_CHARS


def _is_anthropic_model(model: str) -> bool:
    """Check if the model is an Anthropic model."""
    return model.startswith("claude")


def _is_gemini_model(model: str) -> bool:
    """Check if the model is a Google Gemini model."""
    return model.startswith("gemini")


def _get_provider(model: str) -> str:
    """Return wire protocol: 'anthropic', 'gemini', 'openai_chat' (custom OPENAI_BASE_URL), or 'openai'."""
    custom_base = bool(OPENAI_BASE_URL and OPENAI_BASE_URL.strip())
    if _is_anthropic_model(model) and (not custom_base or ANTHROPIC_API_KEY):
        return "anthropic"
    if _is_gemini_model(model) and (not custom_base or GEMINI_API_KEY):
        return "gemini"
    return "openai_chat" if custom_base else "openai"


def _get_default_model() -> str:
    """Get default model based on available API keys."""
    if MODEL:
        return MODEL
    if ANTHROPIC_API_KEY:
        return ANTHROPIC_MODEL_DEFAULT
    if GEMINI_API_KEY:
        return GEMINI_MODEL_DEFAULT
    return OPENAI_MODEL_DEFAULT


def get_review_model() -> str:
    """Get model for PR reviews: REVIEW_MODEL if set, else the review default of the auto-detected provider."""
    if REVIEW_MODEL:
        return REVIEW_MODEL
    default = _get_default_model()
    provider = _get_provider(default)
    if provider == "anthropic":
        return ANTHROPIC_REVIEW_MODEL_DEFAULT
    if provider == "gemini":
        return GEMINI_REVIEW_MODEL_DEFAULT
    return default if provider == "openai_chat" else OPENAI_REVIEW_MODEL_DEFAULT


def _json_schema_note(text_format: dict | None) -> str:
    """Build a JSON schema prompt instruction when native strict JSON schema enforcement is unavailable."""
    fmt = (text_format or {}).get("format", {})
    if fmt.get("type") == "json_schema":
        return "Return a valid JSON object matching this JSON schema and nothing else:\n" + json.dumps(
            fmt["schema"], separators=(",", ":")
        )
    if fmt.get("type") == "json_object":
        return "Return a valid JSON object and nothing else."
    return ""


def _append_system_text(provider: str, data: dict, note: str) -> None:
    """Append an instruction note to the provider payload's system prompt, creating one if absent."""
    if not note:
        return
    if provider == "gemini":
        parts = data.setdefault("systemInstruction", {"parts": []})["parts"]
        if parts:
            parts[0]["text"] += "\n\n" + note
        else:
            parts.append({"text": note})
    else:
        messages = data["messages"]
        if messages and messages[0].get("role") == "system":
            messages[0]["content"] += "\n\n" + note
        else:
            messages.insert(0, {"role": "system", "content": note})


def _build_request(
    messages: list[dict], model: str, reasoning_effort: str | None = None, text_format: dict | None = None
) -> tuple[str, str, dict, dict]:
    """Build provider name, endpoint URL, headers, and base payload for the selected AI API."""
    provider = _get_provider(model)
    if provider == "anthropic":
        assert ANTHROPIC_API_KEY, "Anthropic API key is required for Claude models."
        headers = {
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        data = {
            "model": model,
            "max_tokens": 32000,  # large replies (reviews) exceed 8192; truncated schema output is unusable
            "messages": [m for m in messages if m["role"] != "system"],
        }
        if system := "\n\n".join(m["content"] for m in messages if m["role"] == "system"):
            data["system"] = system
        if not model.startswith(("claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5")):  # adaptive needs 4.6+
            data["thinking"] = {"type": "adaptive"}  # explicit: Opus 4.6-4.8 and Sonnet 4.6 do not think by default
            data["output_config"] = {"effort": reasoning_effort or "medium"}
        if text_format and text_format.get("format", {}).get("type") == "json_schema":
            data.setdefault("output_config", {})["format"] = {
                "type": "json_schema",
                "schema": text_format["format"]["schema"],
            }
        return provider, "https://api.anthropic.com/v1/messages", headers, data

    if provider == "gemini":
        assert GEMINI_API_KEY, "Gemini API key is required for Gemini models."
        headers = {"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}
        gen_config: dict = {"maxOutputTokens": 65536}
        if not model.startswith("gemini-2"):
            effort = reasoning_effort or "medium"
            gen_config["thinkingConfig"] = {"thinkingLevel": "minimal" if effort == "none" else effort}
        if text_format and (fmt := text_format.get("format", {})).get("type") in {"json_object", "json_schema"}:
            gen_config["responseMimeType"] = "application/json"
            if fmt.get("type") == "json_schema":
                gen_config["responseJsonSchema"] = fmt["schema"]
        data = {
            "contents": [
                {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in messages
                if m["role"] != "system"
            ],
            "generationConfig": gen_config,
            "safetySettings": GEMINI_SAFETY_SETTINGS,
        }
        if system := "\n\n".join(m["content"] for m in messages if m["role"] == "system"):
            data["systemInstruction"] = {"parts": [{"text": system}]}
        return (
            provider,
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers,
            data,
        )

    assert OPENAI_API_KEY, "OpenAI API key is required."
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
    if provider == "openai_chat":
        base = OPENAI_BASE_URL.strip().rstrip("/")
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        chat_messages = [m.copy() for m in messages]
        data = {"model": model, "messages": chat_messages}
        if schema_note := _json_schema_note(text_format):
            data["response_format"] = {"type": "json_object"}
            # DeepSeek/Qwen require the word "JSON" in messages, and json_object endpoints need explicit field names
            _append_system_text(provider, data, schema_note)
        return provider, url, headers, data

    data = {"model": model}
    if any(x in model for x in ("gpt-5", "gpt-6")):
        data["reasoning"] = {"effort": reasoning_effort or "medium"}
    if text_format:
        data["text"] = text_format
    return provider, "https://api.openai.com/v1/responses", headers, data


def _poll_openai_response(response_json: dict, headers: dict, timeout: int = 900) -> dict:
    """Poll a background OpenAI response until it reaches a terminal state."""
    response_id = response_json.get("id")
    deadline = time.time() + timeout
    while response_id and response_json.get("status") in {"queued", "in_progress"}:
        if time.time() > deadline:
            raise TimeoutError(f"OpenAI background response {response_id} did not complete within {timeout}s")
        print(f"OpenAI response {response_id} is {response_json.get('status')}; polling...")
        time.sleep(2)
        try:
            r = requests.get(f"https://api.openai.com/v1/responses/{response_id}", headers=headers, timeout=(30, 60))
            if r.status_code >= 500 or r.status_code == 429:  # transient; the deadline above bounds the loop
                print(f"OpenAI poll got {r.status_code}; continuing...")
                continue
            r.raise_for_status()
            response_json = r.json()
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, json.JSONDecodeError) as e:
            print(f"OpenAI poll failed with {e.__class__.__name__}; continuing...")

    if response_id and response_json.get("status") != "completed":
        error = response_json.get("error") or response_json.get("incomplete_details") or response_json.get("status")
        raise RuntimeError(f"OpenAI background response {response_id} ended with {error}")
    return response_json


def _response_text(response_json: dict) -> str:
    """Extract assistant text across OpenAI Responses, Anthropic Messages, Gemini, and Chat Completions responses."""
    if "candidates" in response_json:
        parts = (((response_json.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
        return "".join(p.get("text") or "" for p in parts if p.get("text") and not p.get("thought")).strip()
    if "choices" in response_json:
        content = (((response_json.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        if isinstance(content, list):
            return "".join(b.get("text") or "" for b in content if isinstance(b, dict)).strip()
        return content.strip()
    blocks = response_json.get("content") or [
        c for item in response_json.get("output", []) if item.get("type") == "message" for c in item.get("content", [])
    ]
    return "".join(b.get("text") or "" for b in blocks if b.get("type") in {"output_text", "text"}).strip()


def _response_tool_calls(output_items: list[dict]) -> list[str]:
    """Name tool calls across OpenAI Responses, Anthropic Messages, Gemini parts, and Chat Completions."""
    names = []
    for item in output_items:
        if fc := item.get("functionCall"):
            names.append(fc.get("name") or "")
        elif isinstance(item.get("function"), dict):
            names.append(item["function"].get("name") or "")
        elif (item.get("type") or "").endswith("_call") or item.get("type") in {"tool_use", "server_tool_use"}:
            names.append(item.get("name") or (item.get("type") or "")[: -len("_call")])  # py3.8 floor: no removesuffix
    return names


def _get_usage(response_json: dict) -> dict | None:
    """Return the usage block from an OpenAI, Anthropic, or Gemini response."""
    return response_json.get("usage") or response_json.get("usageMetadata")


def _thinking_tokens(usage: dict) -> int:
    """Return reasoning/thinking tokens across OpenAI, Anthropic, Gemini, and Chat Completions usage shapes."""
    details = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
    return (
        details.get("reasoning_tokens", 0)
        or details.get("thinking_tokens", 0)
        or usage.get("thoughtsTokenCount", 0)
        or 0
    )


def _output_tokens(usage: dict) -> int:
    """Return total billed output tokens (including thinking tokens) across all supported usage shapes."""
    if "candidatesTokenCount" in usage or "thoughtsTokenCount" in usage:
        return (usage.get("candidatesTokenCount", 0) or 0) + (usage.get("thoughtsTokenCount", 0) or 0)
    return usage.get("output_tokens", 0) or usage.get("completion_tokens", 0) or 0


def _add_openai_usage(total_usage: dict | None, response_json: dict) -> dict | None:
    """Add one response's usage block into a cumulative Responses-shaped usage block."""
    if not (usage := _get_usage(response_json)):
        return total_usage
    total_usage = total_usage or {
        "input_tokens": 0,
        "output_tokens": 0,
        "input_tokens_details": {"cache_write_tokens": 0, "cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    }
    input_tokens, cached_tokens, cache_write_tokens = _normalize_usage_tokens(usage)
    total_usage["input_tokens"] += input_tokens
    total_usage["output_tokens"] += _output_tokens(usage)
    total_usage["input_tokens_details"]["cached_tokens"] += cached_tokens
    total_usage["input_tokens_details"]["cache_write_tokens"] += cache_write_tokens
    total_usage["output_tokens_details"]["reasoning_tokens"] += _thinking_tokens(usage)
    return total_usage


def _normalize_usage_tokens(usage: dict) -> tuple[int, int, int]:
    """Return input, cache-read, and cache-write tokens across OpenAI, Anthropic, Gemini, and Chat Completions.

    Anthropic reports cache reads/writes outside input_tokens, so both fold back into the input total and reads count as
    cached — the same normalization ultralytics/automations applies, keeping cross-repo telemetry identical.
    """
    if "promptTokenCount" in usage:
        return usage.get("promptTokenCount", 0) or 0, usage.get("cachedContentTokenCount", 0) or 0, 0
    if "prompt_tokens" in usage:
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens", 0) or usage.get("prompt_cache_hit_tokens", 0) or 0
        return usage.get("prompt_tokens", 0) or 0, cached, 0
    cache_read, cache_write = usage.get("cache_read_input_tokens", 0), usage.get("cache_creation_input_tokens", 0)
    input_tokens = usage.get("input_tokens", 0) + cache_read + cache_write
    details = usage.get("input_tokens_details") or {}
    cached_tokens = details.get("cached_tokens", 0) or cache_read
    cache_write_tokens = details.get("cache_write_tokens", 0) or cache_write
    return input_tokens, cached_tokens, cache_write_tokens


def _openai_usage_cost(usage: dict, model: str) -> float:
    """Compute billed USD cost including cache reads/writes and model-specific long-prompt rates."""
    costs = MODEL_COSTS.get(model, (0.0, 0.0))
    input_tokens, cached_tokens, cache_write_tokens = _normalize_usage_tokens(usage)
    cache_read_rate = 0.1
    if model.startswith("claude-fable-5-"):
        cache_read_rate = 0.025
    elif model.startswith(("claude-opus-5-", "claude-sonnet-5-", "gpt-6.", "gemini-4-", "gemini-helium")):
        cache_read_rate = 0.05
    cache_write_premium = cache_write_tokens * 0.25 if model.startswith(("gpt-5.6-", "gpt-6", "claude")) else 0
    billed_input = input_tokens - cached_tokens * (1 - cache_read_rate) + cache_write_premium
    if model.startswith(("gpt-5.6-", "gpt-6")) and input_tokens > 272000:
        input_rate, output_rate = 2, 1.5
    # $0.50/$2.50 above 100K prompt tokens; usage sums every server-side web search pass, so this never under-tiers
    elif model == "claude-haiku-5-5" and input_tokens > 100000:
        input_rate, output_rate = 5, 5
    else:
        input_rate = output_rate = 1
    return (billed_input * costs[0] * input_rate + _output_tokens(usage) * costs[1] * output_rate) / 1e6


def _format_tool_calls(calls: list[str]) -> str:
    """Format tool calls with per-type counts: '5 tools (2 lookup_value, 3 web_search)'."""
    counts = {}
    for name in calls:
        counts[name] = counts.get(name, 0) + 1
    types = ", ".join(f"{n} {name}" if n > 1 else name for name, n in counts.items())
    return f"{len(calls)} tools" + (f" ({types})" if calls else "")


def _print_openai_usage(
    response_json: dict, model: str, elapsed: float, metadata: str = "", billed_cost: float | None = None
) -> None:
    """Print token/cost telemetry: 'model: 136036→289 tokens (72% cached, 8% cache write), $0.69, 8.9s'."""
    if not (usage := _get_usage(response_json)):
        return
    input_tokens, cached_tokens, cache_write_tokens = _normalize_usage_tokens(usage)
    output_tokens, thinking_tokens = _output_tokens(usage), _thinking_tokens(usage)
    cost = _openai_usage_cost(usage, model) if billed_cost is None else billed_cost
    notes = [
        *(
            f"{round(100 * n / input_tokens)}% {label}"
            for n, label in ((cached_tokens, "cached"), (cache_write_tokens, "cache write"))
            if n and input_tokens
        ),
        *([f"{thinking_tokens} thinking"] if thinking_tokens else []),
    ]
    note_str = f" ({', '.join(notes)})" if notes else ""
    cost_str = f"${cost:.2f}" if cost == 0 or cost >= 0.01 else f"${cost:.5f}"  # match ultralytics/automations
    print(
        f"{model}: {input_tokens}→{output_tokens} tokens{note_str}, {cost_str}, {elapsed:.1f}s{f', {metadata}' if metadata else ''}"
    )


def _post_response(
    url: str, data: dict, headers: dict, retries: int, request_timeout: tuple[int, int], start_attempt: int = 0
) -> tuple[dict, float, int]:
    """Post to the configured AI provider API with transient retry and background polling."""
    for attempt in range(start_attempt, retries + 1):
        try:
            started = time.time()
            r = requests.post(url, json=data, headers=headers, timeout=request_timeout)
            elapsed = r.elapsed.total_seconds()
            success = r.status_code == 200
            print(f"{'✓' if success else '✗'} POST {url} → {r.status_code} ({elapsed:.1f}s)")

            if attempt < retries and (r.status_code >= 500 or r.status_code == 429):
                wait = 10 * 2**attempt if r.status_code == 429 else 2**attempt  # rate limits need longer backoff
                print(f"Retrying {r.status_code} in {wait}s (attempt {attempt + 1}/{retries + 1})...")
                time.sleep(wait)
                continue

            if r.status_code >= 400:
                error_body = r.text
                print(f"API Error {r.status_code}: {error_body}")
                r.reason = f"{r.reason}\n{error_body}"

            r.raise_for_status()
            response_json = r.json()
            if attempt < retries and response_json.get("stop_reason") == "schema_enforcement_failed":
                continue  # Claude's reply broke the schema: discard it and send the request again
            if url.endswith("/responses") and response_json.get("status"):  # only OpenAI Responses carry a status
                response_json = _poll_openai_response(response_json, headers)
                elapsed = time.time() - started
            return response_json, elapsed, attempt
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, json.JSONDecodeError) as e:
            # Retry TLS/read timeouts too, accepting that a response timeout may repeat an already-billed request.
            if attempt < retries:
                print(f"Retrying {e.__class__.__name__} in {2**attempt}s (attempt {attempt + 1}/{retries + 1})...")
                time.sleep(2**attempt)
                continue
            raise


def strict_object_schema(properties: dict) -> dict:
    """Build a strict JSON object schema with every supplied property required and no additional properties."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def json_schema_format(name: str, properties: dict) -> dict:
    """Build a strict Responses API json_schema text_format for an object with all properties required."""
    return {"format": {"type": "json_schema", "name": name, "strict": True, "schema": strict_object_schema(properties)}}


def _check_structured_stop(response_json: dict, model: str, text_format: dict | None, allow_max_tokens: bool = False):
    """Fail clearly when a model refuses or truncates a schema-constrained reply."""
    if not text_format:
        return
    if "candidates" in response_json or "promptFeedback" in response_json:
        finish = ((response_json.get("candidates") or [{}])[0]).get("finishReason")
        block = (response_json.get("promptFeedback") or {}).get("blockReason")
        if block or finish not in {None, "STOP", "MAX_TOKENS"} or (finish == "MAX_TOKENS" and not allow_max_tokens):
            raise RuntimeError(f"{model} stopped with {block or finish}; structured output is incomplete")
        return
    if "choices" in response_json:
        choice = (response_json.get("choices") or [{}])[0]
        finish = choice.get("finish_reason")
        refused = bool((choice.get("message") or {}).get("refusal"))
        if refused or finish == "content_filter" or (finish == "length" and not allow_max_tokens):
            raise RuntimeError(
                f"{model} stopped with {'refusal' if refused else finish}; structured output is incomplete"
            )
        return
    stop_reason = response_json.get("stop_reason")
    refused = any(
        c.get("type") == "refusal"
        for item in response_json.get("output", [])
        if item.get("type") == "message"
        for c in item.get("content", [])
    )
    if (
        refused
        or stop_reason in {"refusal", "schema_enforcement_failed"}
        or (stop_reason == "max_tokens" and not allow_max_tokens)
    ):
        raise RuntimeError(f"{model} stopped with {stop_reason or 'refusal'}; structured output is incomplete")


def _finalize_response_content(response_json: dict, text_format: dict | None) -> str | dict:
    """Extract assistant text, strip code fences, and decode structured JSON output when requested."""
    content = remove_outer_codeblocks(_response_text(response_json))
    if text_format and text_format.get("format", {}).get("type") in ["json_object", "json_schema"]:
        return json.loads(content)
    return content


def _parse_tool_arguments(call: dict) -> dict:
    """Parse function call arguments across OpenAI Responses, Anthropic Messages, Gemini, and Chat Completions."""
    if "functionCall" in call:
        parsed = call["functionCall"].get("args") or {}
    elif "input" in call:
        parsed = call["input"]
    elif isinstance(call.get("function"), dict):
        parsed = json.loads(call["function"].get("arguments") or "{}")
    else:
        parsed = json.loads(call.get("arguments") or "{}")
    if not isinstance(parsed, dict):
        raise TypeError("function call arguments must decode to an object")
    return parsed


def _handle_function_call(call: dict, tool_handlers: dict[str, Callable]) -> dict:
    """Execute one model-requested function call and return the provider's tool-result payload."""
    if "functionCall" in call:
        name = call["functionCall"].get("name")
    elif isinstance(call.get("function"), dict):
        name = call["function"].get("name")
    else:
        name = call.get("name")
    try:
        if name not in tool_handlers:
            raise KeyError(f"Unknown tool: {name}")
        output = tool_handlers[name](**_parse_tool_arguments(call))
        if not isinstance(output, str):
            output = json.dumps(output)
    except Exception as e:
        # The model owns a failed call: it can correct the arguments, use another tool, or report the evidence gap
        print(f"Tool {name} failed: {e!r}")
        output = f"Tool {name} failed: {type(e).__name__}: {e}"
    if "functionCall" in call:
        resp = {"name": name, "response": {"output": output}}
        if call["functionCall"].get("id"):
            resp["id"] = call["functionCall"]["id"]
        return {"functionResponse": resp}
    if call.get("type") == "tool_use":
        return {"type": "tool_result", "tool_use_id": call.get("id"), "content": output}
    if isinstance(call.get("function"), dict):
        return {"role": "tool", "tool_call_id": call.get("id"), "content": output}
    return {"type": "function_call_output", "call_id": call.get("call_id"), "output": output}


def _prepare_conversation(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Copy messages and append Ultralytics system guidance when a system message is present."""
    conversation = [m.copy() for m in messages]
    if conversation and conversation[0].get("role") == "system":
        conversation[0]["content"] += "\n\n" + SYSTEM_PROMPT_ADDITION
    return conversation


def get_agent_response(
    messages: list[dict[str, str]],
    tools: list[dict],
    tool_handlers: dict[str, Callable],
    text_format: dict | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_turns: int = 6,
    max_cost: float = 0.0,
    parallel_tools: bool = False,
    retries: int = 2,
    request_timeout: tuple[int, int] = (30, 300),  # responses are unstreamed, so the read timeout caps generation
) -> str | dict:
    """Run an iterative multi-turn AI agent with application-managed function tools.

    Tools are Responses API definitions; Anthropic, Gemini, and OpenAI-compatible Chat Completions endpoints receive
    their native equivalents. max_cost is a USD ceiling across all turns (0 disables); a tool request after reaching it
    aborts the incomplete agent run. Models missing from MODEL_COSTS disable max_cost loudly; max_turns still bounds.
    parallel_tools runs a turn's batched tool calls concurrently: opt in ONLY when every handler is thread-safe.
    """
    model = model or _get_default_model()
    if max_cost and model not in MODEL_COSTS:
        print(f"WARNING ⚠️ {model} missing from MODEL_COSTS; max_cost budget disabled (max_turns still applies)")
        max_cost = 0.0
    conversation = _prepare_conversation(messages)
    provider, url, headers, base_data = _build_request(conversation, model, reasoning_effort, text_format)
    if provider == "anthropic":
        history, next_input = [], base_data.pop("messages")  # stateless API: every turn resends the full history
        web = [  # OpenAI's web search also opens pages, which Claude's leaves to web fetch
            {"type": "web_search_20250305", "name": "web_search"},
            {
                "type": "web_fetch_20250910",
                "name": "web_fetch",
                "max_content_tokens": 20000,
                # a tool's error can echo a URL the model wrote, which could carry private code out
                "url_sources": {"client_tool_results": {"type": "none"}},
            },
        ]
        base_data["tools"] = web * any(t["type"] == "web_search" for t in tools) + [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["parameters"],
                "strict": t.get("strict", False),
            }
            for t in tools
            if t["type"] != "web_search"
        ]
        base_data["cache_control"] = {"type": "ephemeral"}  # automatic caching re-reads the history each turn
    elif provider == "gemini":
        history, next_input = [], base_data.pop("contents")
        declarations = [
            {"name": t["name"], "description": t["description"], "parametersJsonSchema": t["parameters"]}
            for t in tools
            if t["type"] != "web_search"
        ]
        if declarations:
            base_data["tools"] = [{"functionDeclarations": declarations}]
            # Gemini 3/4 combine structured outputs with function calling; legacy Gemini 2 rejects the pair
            if model.startswith("gemini-2"):
                base_data["generationConfig"].pop("responseMimeType", None)
                base_data["generationConfig"].pop("responseJsonSchema", None)
                _append_system_text(provider, base_data, _json_schema_note(text_format))
        if any(t["type"] == "web_search" for t in tools):  # Google Search grounding ToS bars unattributed PR replies
            _append_system_text(provider, base_data, "Unavailable in this run, so never call them: web_search.")
    elif provider == "openai_chat":
        if any(t["type"] == "web_search" for t in tools):
            _append_system_text(provider, base_data, "Unavailable in this run, so never call them: web_search.")
        history, next_input = [], base_data.pop("messages")
        chat_tools = [
            {
                "type": "function",
                "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]},
            }
            for t in tools
            if t["type"] != "web_search"
        ]
        if chat_tools:
            base_data["tools"] = chat_tools
    else:
        next_input = conversation
        base_data.update(
            {
                "service_tier": "default",
                "store": True,
                "tools": tools,
                "parallel_tool_calls": True,  # batched tool calls share one turn, so the history is re-billed fewer times
                "prompt_cache_key": f"agent-run:{uuid4().hex}",
                # Overflow guard only: compaction drops verbatim evidence, so fire only at the 272k billing boundary
                "context_management": [{"type": "compaction", "compact_threshold": 272_000}],
            }
        )

    tool_calls = []
    total_elapsed = 0.0
    total_cost = 0.0
    total_usage = None
    previous_response_id = None
    tool_choice = "auto" if max_turns > 0 else "none"
    repaired = False
    # Up to two tool-free turns follow the tool turns: a forced synthesis once max_turns is spent, then one repair
    # of a malformed structured reply.
    for turn in range(max_turns + 2):
        if provider == "anthropic":
            history += next_input
            data = {**base_data, "messages": history}
            if base_data["tools"]:
                data["tool_choice"] = {"type": tool_choice}
        elif provider == "gemini":
            history += next_input
            data = {**base_data, "contents": history}
            if base_data.get("tools"):
                data["toolConfig"] = {"functionCallingConfig": {"mode": tool_choice.upper()}}
        elif provider == "openai_chat":
            history += next_input
            data = {**base_data, "messages": history}
            if base_data.get("tools"):
                data["tool_choice"] = tool_choice
        else:
            data = {**base_data, "input": next_input, "tool_choice": tool_choice}
            if previous_response_id:
                data["previous_response_id"] = previous_response_id
        response_json, elapsed, _ = _post_response(
            url, data, headers, retries if tool_choice == "auto" else max(retries, 2), request_timeout
        )
        total_elapsed += elapsed
        total_usage = _add_openai_usage(total_usage, response_json)
        previous_response_id = response_json.get("id")
        if provider == "anthropic":
            output_items = response_json.get("content", [])
            history.append({"role": "assistant", "content": output_items})  # echoed verbatim, thinking blocks included
        elif provider == "gemini":
            content_obj = ((response_json.get("candidates") or [{}])[0]).get("content") or {}
            output_items = content_obj.get("parts") or []
            if output_items:  # echoed verbatim so Gemini thoughtSignature parts survive multi-turn tool loops
                history.append({"role": content_obj.get("role", "model"), "parts": output_items})
        elif provider == "openai_chat":
            message = ((response_json.get("choices") or [{}])[0]).get("message") or {}
            output_items = message.get("tool_calls") or []
            if message:  # preserve reasoning_content and non-empty tool_calls; drop empty tool_calls: []
                history.append({**{k: v for k, v in message.items() if k != "tool_calls" or v}, "role": "assistant"})
        else:
            output_items = response_json.get("output", [])
        if any(item.get("type") == "compaction" for item in output_items):
            print("WARNING ⚠️ context compacted server-side; earlier tool results are summarized, not verbatim")
        turn_calls = _response_tool_calls(output_items)
        turn_cost = (
            _openai_usage_cost(_get_usage(response_json) or {}, model)
            + turn_calls.count("web_search") * WEB_SEARCH_CALL_COST
        )
        total_cost += turn_cost
        tool_calls += turn_calls
        _print_openai_usage(
            response_json,
            model,
            elapsed,
            f"turn {turn + 1 if tool_choice == 'auto' else 'final'}/{max_turns}, {_format_tool_calls(turn_calls)}",
            turn_cost,
        )
        if provider == "gemini":
            function_calls = [item for item in output_items if item.get("functionCall")]
        elif provider == "openai_chat":
            function_calls = [item for item in output_items if isinstance(item.get("function"), dict)]
        else:
            function_calls = [item for item in output_items if item.get("type") in {"function_call", "tool_use"}]
        paused = provider == "anthropic" and response_json.get("stop_reason") == "pause_turn"
        _check_structured_stop(response_json, model, text_format, allow_max_tokens=not repaired)

        if function_calls or paused:
            if provider == "openai" and not previous_response_id:
                raise RuntimeError("OpenAI response did not include an id for server-managed continuation")
            if function_calls and tool_choice == "none":
                raise RuntimeError(f"Agent requested tools on a tool-free final turn after {max_turns} turns")
            if max_cost and total_cost >= max_cost:
                raise RuntimeError(f"Agent cost budget ${max_cost:.2f} reached before requested tools could run")
            if paused:  # resend the history unchanged to resume the search, which still runs under tool_choice none
                next_input = []
                if turn + 1 >= max_turns:
                    tool_choice = "none"
                continue
            if parallel_tools and len(function_calls) > 1:  # opt-in contract: handlers must be thread-safe
                with ThreadPoolExecutor(max_workers=min(8, len(function_calls))) as pool:
                    outputs = list(pool.map(lambda call: _handle_function_call(call, tool_handlers), function_calls))
            else:
                outputs = [_handle_function_call(call, tool_handlers) for call in function_calls]
            if provider == "anthropic":
                next_input = [{"role": "user", "content": outputs}]
            elif provider == "gemini":
                next_input = [{"role": "user", "parts": outputs}]
            else:
                next_input = outputs
            if turn + 1 >= max_turns:  # tool turns are spent: the next turn must synthesize from what was gathered
                instruction = (
                    "You have used all available tool-calling steps. Do not call tools. Synthesize the gathered tool "
                    "results and return the best final answer now in the required response format. If the gathered "
                    "context is incomplete, say so in the final answer instead of dumping raw tool output."
                )
                if provider == "gemini":
                    if outputs:  # Gemini requires strict 1:1 functionResponse parts without sibling text parts
                        outputs[-1]["functionResponse"]["response"]["note"] = instruction
                elif provider != "anthropic":
                    next_input.append({"role": "user", "content": instruction})
                # Text after tool results ends Claude's turn, which a web search deferred behind this batch rejects
                elif {b.get("id") for b in output_items if b.get("type") == "server_tool_use"} <= {
                    b.get("tool_use_id") for b in output_items
                }:
                    outputs.append({"type": "text", "text": instruction})
                tool_choice = "none"
            continue

        try:
            content = _finalize_response_content(response_json, text_format)
        except json.JSONDecodeError as e:
            # A completed reply can still carry malformed or cut-off JSON; ask once for the full object before failing
            text = _response_text(response_json)
            print(f"Malformed structured output ({e}) in {len(text)} chars ending {text[-200:]!r}")
            if repaired or (provider == "openai" and not previous_response_id) or turn == max_turns + 1:
                raise
            repaired = True
            repair_prompt = (
                f"Your previous reply was not valid JSON for the required response format ({e}). "
                "Return the complete JSON object now, and nothing else."
            )
            next_input = (
                [{"role": "user", "parts": [{"text": repair_prompt}]}]
                if provider == "gemini"
                else [{"role": "user", "content": repair_prompt}]
            )
            tool_choice = "none"
            continue
        _print_openai_usage(
            {"usage": total_usage},
            model,
            total_elapsed,
            f"agent total, {turn + 1} turns, {_format_tool_calls(tool_calls)}",
            total_cost,
        )
        return content
    raise RuntimeError(f"Agent did not produce a final response within {max_turns} turns")


def get_response(
    messages: list[dict[str, str]],
    check_links: bool = True,
    remove: list[str] = (" @giscus[bot]",),
    reasoning_effort: str | None = None,
    text_format: dict | None = None,
    model: str | None = None,
    retries: int = 2,
) -> str | dict:
    """Generates a completion using OpenAI, Anthropic, Google Gemini, or an OpenAI-compatible API with retry logic."""
    model = model or _get_default_model()
    messages = _prepare_conversation(messages)

    attempt = 0
    while attempt <= retries:
        provider, url, headers, data = _build_request(messages, model, reasoning_effort, text_format)
        if provider == "openai":
            data.update({"input": messages, "store": False})
            if model.startswith(("gpt-5.6-luna", "gpt-6-luna")):
                data["prompt_cache_options"] = {"mode": "explicit"}  # disable costly implicit writes for one-shot calls

        response_json, elapsed, attempt = _post_response(url, data, headers, retries, (30, 900), attempt)
        _print_openai_usage(response_json, model, elapsed)
        _check_structured_stop(response_json, model, text_format)
        try:
            content = _finalize_response_content(response_json, text_format)
        except json.JSONDecodeError as e:
            if attempt < retries:
                print(f"Retrying {e.__class__.__name__} in {2**attempt}s (attempt {attempt + 1}/{retries + 1})...")
                time.sleep(2**attempt)
                attempt += 1
                continue
            raise
        if isinstance(content, dict):
            return content

        for x in remove:
            content = content.replace(x, "")

        # Retry on bad links, feeding the broken URLs back so the model fixes them instead of rolling the dice
        if check_links and (bad_urls := check_links_in_string(content, return_bad=True)[1]):
            if attempt < retries:
                print(f"Bad URLs detected, retrying with feedback: {bad_urls}")
                feedback = [
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": "Broken links in your reply: " + ", ".join(bad_urls) + ". "
                        "Rewrite the full reply, replacing each broken link with a working one or removing it.",
                    },
                ]
                messages = [*messages, *feedback]
                attempt += 1
                continue
            content = check_links_in_string(content, replace=True)  # final attempt: salvage via redirects/search

        return content


def get_pr_open_response(
    repository: str,
    diff: tuple[str, list[str]],
    title: str,
    username: str,
    available_labels: dict,
    description: str = "",
    repository_context: str = "",
    summarize: bool = True,
    current_labels: list | None = None,
) -> dict:
    """Generate a PR summary and labels in a single API call."""
    diff_text, skipped_files = diff
    is_large = len(diff_text) > MAX_PROMPT_CHARS

    filtered_labels = filter_labels(available_labels, current_labels) if available_labels else {}
    labels_str = "\n".join(f"- {name}: {description}" for name, description in filtered_labels.items())
    summary_instructions = get_pr_summary_guidelines() if summarize else "Return an empty summary string."
    label_instructions = (
        "Array of 1-3 most relevant label names. Only use Alert with high confidence for inappropriate PRs. "
        f"Return an empty array if no label is relevant. Available labels:\n{labels_str}"
        if filtered_labels
        else "Return an empty labels array."
    )
    prompt = f"""You are processing a new GitHub PR by @{username} for the {repository} repository.

Repository context: {repository_context or "No additional metadata provided."}
PR description: {description[:8000] or "No description provided."}

Generate 2 outputs in a single JSON response for the PR titled '{title}' with the following diff:
{diff_text[:MAX_PROMPT_CHARS]}{format_skipped_files_note(skipped_files)}


--- FIRST JSON OUTPUT (PR SUMMARY) ---
{summary_instructions}

--- SECOND JSON OUTPUT (PR LABELS) ---
{label_instructions}"""

    messages = [
        {"role": "system", "content": "You are an Ultralytics AI assistant processing GitHub PRs."},
        {"role": "user", "content": prompt},
    ]
    result = get_response(
        messages,
        text_format=json_schema_format(
            "pr_open_response",
            {
                "summary": {"type": "string", "description": "PR summary with emoji sections"},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Array of label names"},
            },
        ),
    )
    available = {name.lower(): name for name in filtered_labels}  # never apply an excluded or unknown label
    result["labels"] = [available[label.lower()] for label in result.get("labels", []) if label.lower() in available]
    if is_large and result.get("summary"):
        result["summary"] = (
            "**WARNING ⚠️** this PR is very large, summary may not cover all changes.\n\n" + result["summary"]
        )
    result["skipped_files"] = skipped_files
    return result
