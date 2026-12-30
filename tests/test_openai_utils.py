# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import json
from unittest.mock import ANY, MagicMock, call, patch

import pytest
import requests

from actions.utils.openai_utils import (
    ANTHROPIC_MODEL_DEFAULT,
    ANTHROPIC_REVIEW_MODEL_DEFAULT,
    GEMINI_MODEL_DEFAULT,
    GEMINI_REVIEW_MODEL_DEFAULT,
    MAX_PROMPT_CHARS,
    MODEL_COSTS,
    OPENAI_MODEL_DEFAULT,
    OPENAI_REVIEW_MODEL_DEFAULT,
    _is_anthropic_model,
    _is_gemini_model,
    _openai_usage_cost,
    _response_tool_calls,
    get_agent_response,
    get_pr_open_response,
    get_response,
    get_review_model,
    remove_outer_codeblocks,
    sanitize_ai_text,
)


def test_default_models():
    """Test canonical default models are priced so max_cost budgets stay enforceable."""
    assert OPENAI_MODEL_DEFAULT == "gpt-6-luna"
    assert OPENAI_REVIEW_MODEL_DEFAULT == "gpt-6-luna"
    assert ANTHROPIC_MODEL_DEFAULT == "claude-haiku-5-5"
    assert ANTHROPIC_REVIEW_MODEL_DEFAULT == "claude-haiku-5-5"
    assert GEMINI_MODEL_DEFAULT == "gemini-helium"
    assert GEMINI_REVIEW_MODEL_DEFAULT == "gemini-helium"
    for model in (
        OPENAI_MODEL_DEFAULT,
        OPENAI_REVIEW_MODEL_DEFAULT,
        ANTHROPIC_MODEL_DEFAULT,
        ANTHROPIC_REVIEW_MODEL_DEFAULT,
        GEMINI_MODEL_DEFAULT,
        GEMINI_REVIEW_MODEL_DEFAULT,
        "gemini-4-neon",
        "deepseek-flash",
        "deepseek-v4-pro",
        "kimi-k3.2-flash",
        "glm-5.3-flash",
        "qwen4-35b-a3b",
        "mimo-v2.6-flash",
    ):
        assert model in MODEL_COSTS  # unpriced models disable max_cost budgets and misreport cost telemetry
    assert MODEL_COSTS["gpt-5.6-sol"] == (5.00, 30.00)
    assert MODEL_COSTS["gpt-5.6-terra"] == (2.00, 12.00)
    assert MODEL_COSTS["gpt-5.6-luna"] == (0.20, 1.20)
    assert MODEL_COSTS["gpt-6-sol"] == (2.00, 10.00)
    assert MODEL_COSTS["gpt-6-luna"] == (0.10, 0.50)


def test_gpt_6_cost_includes_cache_write_and_long_context_rates():
    """GPT-5.6/GPT-6 cache writes bill at 125%, with long requests at 2x input and 1.5x output."""
    usage = {
        "input_tokens": 1000,
        "input_tokens_details": {"cached_tokens": 200, "cache_write_tokens": 300},
        "output_tokens": 100,
    }
    expected = ((1000 - 200 * 0.9 + 300 * 0.25) * 2.00 + 100 * 10.00) / 1e6
    assert _openai_usage_cost(usage, "gpt-6-sol") == expected
    usage["input_tokens"] = 272001
    expected = ((272001 - 200 * 0.9 + 300 * 0.25) * 2.00 * 2 + 100 * 10.00 * 1.5) / 1e6
    assert _openai_usage_cost(usage, "gpt-6-sol") == expected
    turns = [{"input_tokens": 150000, "output_tokens": 0}] * 2
    assert sum(_openai_usage_cost(turn, "gpt-5.6-luna") for turn in turns) == 0.06
    assert _openai_usage_cost({"input_tokens": 300000, "output_tokens": 0}, "gpt-5.6-luna") == 0.12
    old_model_expected = ((1000 - 200 * 0.9) * 5.00 + 100 * 30.00) / 1e6
    assert _openai_usage_cost({**usage, "input_tokens": 1000}, "gpt-5.5") == old_model_expected
    # GPT-6.1/6.2 read their cache at 5% of input
    expected = ((272001 - 200 * 0.95 + 300 * 0.25) * 1.00 * 2 + 100 * 5.00 * 1.5) / 1e6
    assert _openai_usage_cost(usage, "gpt-6.1-terra") == pytest.approx(expected)
    assert _openai_usage_cost(usage, "gpt-6.2-sol") == pytest.approx(expected * 2)


def test_claude_cost_matches_published_rate_card():
    """Claude costs match the published $/MTok rate card: Haiku 5.5's two prompt-length tiers and per-model cache reads."""
    # Haiku 5.5 base input, 5m cache write, cache read, output: $0.10/$0.125/$0.01/$0.50 up to 100K prompt tokens
    # (uncached + cache writes + cache reads), and $0.50/$0.625/$0.05/$2.50 for the whole request above that
    for uncached, card in ((20000, (0.10, 0.125, 0.01, 0.50)), (20001, (0.50, 0.625, 0.05, 2.50))):
        usage = {
            "input_tokens": uncached,
            "cache_creation_input_tokens": 20000,
            "cache_read_input_tokens": 60000,
            "output_tokens": 1000,
        }
        expected = (uncached * card[0] + 20000 * card[1] + 60000 * card[2] + 1000 * card[3]) / 1e6
        assert _openai_usage_cost(usage, "claude-haiku-5-5") == pytest.approx(expected)
    reads = {"input_tokens": 0, "cache_read_input_tokens": 1_000_000, "output_tokens": 0}
    for model, rate in (
        ("claude-fable-5-1", 0.25),
        ("claude-fable-5-2", 0.20),
        ("claude-opus-5", 0.50),
        ("claude-opus-5-5", 0.20),
        ("claude-opus-5-6", 0.20),
        ("claude-sonnet-5-5", 0.10),
        ("claude-sonnet-5-6", 0.10),
    ):
        assert _openai_usage_cost(reads, model) == pytest.approx(rate)


def test_is_anthropic_model():
    """Test model provider detection."""
    assert _is_anthropic_model("claude-sonnet-4-6") is True
    assert _is_anthropic_model("claude-haiku-4-5-20251001") is True
    assert _is_anthropic_model("claude-opus-4-7") is True
    assert _is_anthropic_model("gpt-5.6-terra") is False
    assert _is_anthropic_model("gpt-5-mini-2025-08-07") is False


def test_response_tool_calls():
    """Test Responses API tool-call item naming, including hosted tools without a name field."""
    output_items = [
        {"type": "function_call", "name": "lookup_value"},
        {"type": "web_search_call"},
        {"type": "message"},
        {"type": "function_call_output"},
    ]
    assert _response_tool_calls(output_items) == ["lookup_value", "web_search"]


def test_remove_outer_codeblocks():
    """Test removing outer code block markers from strings."""
    # Test with python code block
    input_str = "```python\ndef test():\n    return True\n```"
    expected = "def test():\n    return True"
    assert remove_outer_codeblocks(input_str) == expected

    # Test with no language specified
    input_str = "```\ndef test():\n    return True\n```"
    expected = "def test():\n    return True"
    assert remove_outer_codeblocks(input_str) == expected

    # Test with no code blocks
    input_str = "def test():\n    return True"
    assert remove_outer_codeblocks(input_str) == input_str


def test_get_review_model_override():
    """Test review model override logic."""
    with patch("actions.utils.openai_utils.REVIEW_MODEL", "claude-opus-4-7"), patch(
        "actions.utils.openai_utils.MODEL", "gpt-5.6-terra"
    ):
        assert get_review_model() == "claude-opus-4-7"


def test_get_review_model_fallback():
    """Test review model falls back to the review default of the auto-detected provider."""
    with patch("actions.utils.openai_utils.REVIEW_MODEL", None), patch("actions.utils.openai_utils.MODEL", None), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", None
    ):
        with patch("actions.utils.openai_utils.ANTHROPIC_API_KEY", None), patch(
            "actions.utils.openai_utils.GEMINI_API_KEY", None
        ):
            assert get_review_model() == OPENAI_REVIEW_MODEL_DEFAULT
        with patch("actions.utils.openai_utils.ANTHROPIC_API_KEY", None), patch(
            "actions.utils.openai_utils.GEMINI_API_KEY", "test-key"
        ):
            assert get_review_model() == GEMINI_REVIEW_MODEL_DEFAULT
        with patch("actions.utils.openai_utils.ANTHROPIC_API_KEY", "test-key"):  # Anthropic-only setups must not
            assert get_review_model() == ANTHROPIC_REVIEW_MODEL_DEFAULT  # fall back to a model needing an OpenAI key

    with patch("actions.utils.openai_utils.REVIEW_MODEL", None), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", None
    ):
        with patch("actions.utils.openai_utils.MODEL", "claude-sonnet-5"):
            assert get_review_model() == ANTHROPIC_REVIEW_MODEL_DEFAULT
        with patch("actions.utils.openai_utils.MODEL", "gemini-4-neon"):
            assert get_review_model() == GEMINI_REVIEW_MODEL_DEFAULT

    # Custom OpenAI-compatible endpoints keep the user's configured model instead of substituting gpt-6-luna
    with patch("actions.utils.openai_utils.REVIEW_MODEL", None), patch(
        "actions.utils.openai_utils.MODEL", "deepseek-flash"
    ), patch("actions.utils.openai_utils.OPENAI_BASE_URL", "https://api.deepseek.com/v1"):
        assert get_review_model() == "deepseek-flash"


@patch("requests.post")
def test_get_response(mock_post):
    """Test OpenAI Responses API completion function with mocked response."""
    # Setup mock response with Responses API structure
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.elapsed.total_seconds.return_value = 1.5
    mock_response.json.return_value = {
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "Test response from OpenAI"}],
            }
        ]
    }
    mock_post.return_value = mock_response

    # Test with basic messages
    messages = [{"role": "system", "content": "You are a helpful assistant"}, {"role": "user", "content": "Hello"}]

    # Use a context manager for the environment variable
    with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}, clear=False), patch(
        "actions.utils.openai_utils.OPENAI_API_KEY", "test-key"
    ):
        result = get_response(messages, check_links=False)

    assert result == "Test response from OpenAI"
    mock_post.assert_called_once()
    assert mock_post.call_args.kwargs["json"]["prompt_cache_options"] == {"mode": "explicit"}


@pytest.mark.parametrize("agent", [False, True])
@pytest.mark.parametrize("failures", [1, 3])
@patch("time.sleep")
@patch("requests.post")
def test_response_read_timeout_retries(mock_post, mock_sleep, agent, failures):
    """Read timeouts recover with bounded backoff in both completion and agent requests."""
    response = MagicMock(status_code=200)
    response.elapsed.total_seconds.return_value = 1.0
    response.json.return_value = {
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "recovered"}]}]
    }
    mock_post.side_effect = [requests.exceptions.ReadTimeout()] * failures + [response]
    kwargs = {"tools": [], "tool_handlers": {}} if agent else {"check_links": False}
    generate = get_agent_response if agent else get_response
    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"):
        if failures > 2:
            with pytest.raises(requests.exceptions.ReadTimeout):
                generate([{"role": "user", "content": "Hello"}], model=OPENAI_MODEL_DEFAULT, retries=2, **kwargs)
        else:
            assert (
                generate([{"role": "user", "content": "Hello"}], model=OPENAI_MODEL_DEFAULT, retries=2, **kwargs)
                == "recovered"
            )
    assert mock_post.call_count == min(failures + 1, 3)
    assert mock_sleep.call_args_list == [call(2**attempt) for attempt in range(min(failures, 2))]


@patch("time.sleep")
@patch("requests.post")
def test_get_response_retries_rate_limits(mock_post, mock_sleep):
    """Test a 429 response is retried with a longer backoff than server errors."""
    limited = MagicMock()
    limited.status_code = 429
    limited.elapsed.total_seconds.return_value = 0.1
    ok = MagicMock()
    ok.status_code = 200
    ok.elapsed.total_seconds.return_value = 1.0
    ok.json.return_value = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "recovered"}]}]}
    mock_post.side_effect = [limited, ok]

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"):
        result = get_response([{"role": "user", "content": "Hello"}], check_links=False, retries=1)

    assert result == "recovered"
    assert mock_post.call_count == 2
    mock_sleep.assert_called_once_with(10)  # 10 * 2**0, not the 2**0 server-error backoff


@patch("requests.post")
@patch("actions.utils.openai_utils.check_links_in_string")
def test_get_response_with_link_check(mock_check_links, mock_post):
    """Test get_response with link checking."""
    # Setup mocks with Responses API structure
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.elapsed.total_seconds.return_value = 2.0
    mock_response.json.return_value = {
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "Response with https://example.com link"}],
            }
        ]
    }
    mock_post.return_value = mock_response
    mock_check_links.return_value = (True, [])

    messages = [{"role": "user", "content": "Hello"}]

    # Use a context manager for the environment variable
    with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}, clear=False), patch(
        "actions.utils.openai_utils.OPENAI_API_KEY", "test-key"
    ):
        result = get_response(messages)

    assert result == "Response with https://example.com link"
    mock_check_links.assert_called_once()


@patch("requests.post")
def test_get_agent_response_calls_function_tools(mock_post):
    """Test iterative Responses API agent calls local tools and returns structured output."""
    first_response = MagicMock()
    first_response.status_code = 200
    first_response.elapsed.total_seconds.return_value = 1.0
    first_response.json.return_value = {
        "id": "resp_first",
        "output": [
            {
                "type": "function_call",
                "call_id": "call_123",
                "name": "lookup_value",
                "arguments": '{"value": "abc"}',
            },
            {"type": "web_search_call"},
        ],
        "usage": {
            "input_tokens": 10,
            "input_tokens_details": {"cached_tokens": 4, "cache_write_tokens": 3},
            "output_tokens": 5,
        },
    }
    second_response = MagicMock()
    second_response.status_code = 200
    second_response.elapsed.total_seconds.return_value = 1.0
    second_response.json.return_value = {
        "id": "resp_second",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": '{"comments": [], "summary": "done"}'}],
            }
        ],
        "usage": {
            "input_tokens": 20,
            "input_tokens_details": {"cached_tokens": 8, "cache_write_tokens": 6},
            "output_tokens": 7,
        },
    }
    mock_post.side_effect = [first_response, second_response]

    schema = {
        "type": "object",
        "properties": {"comments": {"type": "array"}, "summary": {"type": "string"}},
        "required": ["comments", "summary"],
        "additionalProperties": False,
    }
    tools = [
        {
            "type": "function",
            "name": "lookup_value",
            "description": "Lookup a value.",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            "strict": True,
        }
    ]

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"), patch("builtins.print") as mock_print:
        result = get_agent_response(
            [{"role": "user", "content": "review"}],
            tools=tools,
            tool_handlers={"lookup_value": lambda value: {"found": value}},
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            retries=0,
        )

    assert result == {"comments": [], "summary": "done"}
    assert mock_post.call_count == 2
    first_payload = mock_post.call_args_list[0].kwargs["json"]
    assert first_payload["store"] is True
    assert first_payload["service_tier"] == "default"
    assert first_payload["reasoning"] == {"effort": "medium"}
    assert first_payload["context_management"] == [{"type": "compaction", "compact_threshold": 272_000}]
    assert first_payload["prompt_cache_key"].startswith("agent-run:")
    assert "include" not in first_payload
    assert "previous_response_id" not in first_payload
    assert first_payload["input"] == [{"role": "user", "content": "review"}]
    second_payload = mock_post.call_args_list[1].kwargs["json"]
    assert second_payload["previous_response_id"] == "resp_first"
    assert second_payload["prompt_cache_key"] == first_payload["prompt_cache_key"]
    second_input = second_payload["input"]
    assert second_input == [
        {
            "type": "function_call_output",
            "call_id": "call_123",
            "output": '{"found": "abc"}',
        }
    ]
    printed = "\n".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)
    assert "turn 1/6, 2 tools (lookup_value, web_search)" in printed
    assert "turn 2/6, 0 tools" in printed
    assert "30→12 tokens (40% cached, 30% cache write), $0.01" in printed
    assert "agent total, 2 turns, 2 tools (lookup_value, web_search)" in printed
    assert "Agent tool turn" not in printed  # tool names live in the per-turn usage line now


@patch("requests.post")
def test_get_agent_response_summarizes_after_max_turns(mock_post):
    """Test max-turn exhaustion makes a final no-tool synthesis call."""
    tool_response = MagicMock()
    tool_response.status_code = 200
    tool_response.elapsed.total_seconds.return_value = 1.0
    tool_response.json.return_value = {
        "id": "resp_tool",
        "output": [
            {
                "type": "function_call",
                "call_id": "call_123",
                "name": "lookup_value",
                "arguments": '{"value": "abc"}',
            }
        ],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    final_response = MagicMock()
    final_response.status_code = 200
    final_response.elapsed.total_seconds.return_value = 1.0
    final_response.json.return_value = {
        "id": "resp_final",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": '{"comments": [], "summary": "synthesized"}'}],
            }
        ],
        "usage": {"input_tokens": 20, "output_tokens": 7},
    }
    mock_post.side_effect = [tool_response, requests.exceptions.ConnectTimeout(), final_response]

    schema = {
        "type": "object",
        "properties": {"comments": {"type": "array"}, "summary": {"type": "string"}},
        "required": ["comments", "summary"],
        "additionalProperties": False,
    }
    tools = [
        {
            "type": "function",
            "name": "lookup_value",
            "description": "Lookup a value.",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            "strict": True,
        }
    ]

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"), patch(
        "actions.utils.openai_utils.time.sleep"
    ) as mock_sleep:
        result = get_agent_response(
            [{"role": "user", "content": "review"}],
            tools=tools,
            tool_handlers={"lookup_value": lambda value: f"raw tool output for {value}"},
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            max_turns=1,
            retries=0,
        )

    assert result == {"comments": [], "summary": "synthesized"}
    assert mock_post.call_count == 3
    mock_sleep.assert_called_once_with(1)
    final_payload = mock_post.call_args_list[2].kwargs["json"]
    assert final_payload["tools"] == tools
    assert final_payload["tool_choice"] == "none"
    assert final_payload["previous_response_id"] == "resp_tool"
    assert final_payload["input"][0] == {
        "type": "function_call_output",
        "call_id": "call_123",
        "output": "raw tool output for abc",
    }
    assert "Synthesize the gathered tool results" in final_payload["input"][-1]["content"]


@patch("requests.post")
def test_get_agent_response_repairs_malformed_json(mock_post):
    """Test a completed reply with cut-off structured JSON gets one tool-free repair turn before failing."""
    truncated = MagicMock(status_code=200)
    truncated.elapsed.total_seconds.return_value = 1.0
    truncated.json.return_value = {
        "id": "resp_truncated",
        "status": "completed",
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": '{"comments": [], "summary": "cut'}]}
        ],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    repaired = MagicMock(status_code=200)
    repaired.elapsed.total_seconds.return_value = 1.0
    repaired.json.return_value = {
        "id": "resp_repaired",
        "status": "completed",
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": '{"comments": [], "summary": "ok"}'}]}
        ],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    mock_post.side_effect = [truncated, repaired]
    text_format = {"format": {"type": "json_schema", "name": "review", "strict": True, "schema": {"type": "object"}}}

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"):
        result = get_agent_response(
            [{"role": "user", "content": "review"}], tools=[], tool_handlers={}, text_format=text_format, retries=0
        )

    assert result == {"comments": [], "summary": "ok"}
    assert mock_post.call_count == 2
    repair_payload = mock_post.call_args_list[1].kwargs["json"]
    assert repair_payload["tool_choice"] == "none"
    assert repair_payload["previous_response_id"] == "resp_truncated"
    assert "not valid JSON" in repair_payload["input"][0]["content"]

    mock_post.side_effect = [truncated, truncated]
    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"), pytest.raises(json.JSONDecodeError):
        get_agent_response(
            [{"role": "user", "content": "review"}], tools=[], tool_handlers={}, text_format=text_format, retries=0
        )


@patch("requests.post")
def test_get_response_anthropic(mock_post):
    """Test Anthropic Messages API completion function with mocked response."""
    # Setup mock response with Anthropic Messages API structure
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.elapsed.total_seconds.return_value = 1.5
    mock_response.json.return_value = {
        "content": [{"type": "text", "text": "Test response from Claude"}],
        "usage": {
            "input_tokens": 50,
            "cache_read_input_tokens": 900,
            "cache_creation_input_tokens": 50,
            "output_tokens": 20,
        },
    }
    mock_post.return_value = mock_response

    messages = [{"role": "system", "content": "You are a helpful assistant"}, {"role": "user", "content": "Hello"}]

    with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "test-key"}, clear=False), patch(
        "actions.utils.openai_utils.ANTHROPIC_API_KEY", "test-key"
    ), patch("builtins.print") as mock_print:
        result = get_response(messages, check_links=False, model="claude-sonnet-4-6")

    assert result == "Test response from Claude"
    printed = "\n".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)
    # Cache reads/writes fold into input, reads at 0.1x and writes at 1.25x, matching ultralytics/automations telemetry
    assert "1000→20 tokens (90% cached, 5% cache write), $0.00091" in printed
    mock_post.assert_called_once()
    assert mock_post.call_args[0][0] == "https://api.anthropic.com/v1/messages"
    payload = mock_post.call_args.kwargs["json"]
    assert payload["system"].startswith("You are a helpful assistant\n\nGuidance:")
    assert payload["messages"] == [{"role": "user", "content": "Hello"}]
    assert payload["thinking"] == {"type": "adaptive"}
    assert payload["output_config"] == {"effort": "medium"}


@pytest.mark.parametrize("deferred_search", [False, True])
@patch("requests.post")
def test_get_agent_response_anthropic_tool_loop(mock_post, deferred_search):
    """Claude runs the same agent loop: mapped tools, verbatim history, pause_turn resume, tool results, synthesis."""
    search = [
        {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "docs"}},
        {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": []},
    ]
    paused = {"id": "msg_1", "content": search, "stop_reason": "pause_turn", "usage": {"input_tokens": 10}}
    lookup = {"type": "tool_use", "id": "toolu_1", "name": "lookup_value", "input": {"value": "abc"}}
    second_search = search[:1] if deferred_search else search  # a search deferred behind the client tool call
    tool_turn = {
        "id": "msg_2",
        "content": [{"type": "thinking", "thinking": "", "signature": "sig"}, *second_search, lookup],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5},
    }
    final = {
        "id": "msg_3",
        "content": [{"type": "text", "text": '{"comments": [], "summary": "done"}'}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    responses = []
    for body in (paused, tool_turn, final):
        response = MagicMock(status_code=200)
        response.elapsed.total_seconds.return_value = 1.0
        response.json.return_value = body
        responses.append(response)
    mock_post.side_effect = responses
    function_tool = {
        "type": "function",
        "name": "lookup_value",
        "description": "Lookup a value.",
        "parameters": {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
        "strict": True,
    }
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}

    with patch("actions.utils.openai_utils.ANTHROPIC_API_KEY", "test-key"), patch("builtins.print") as mock_print:
        result = get_agent_response(
            [{"role": "system", "content": "Review."}, {"role": "user", "content": "review"}],
            tools=[{"type": "web_search"}, function_tool],
            tool_handlers={"lookup_value": lambda value: {"found": value}},
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            model="claude-haiku-5-5",
            reasoning_effort="high",
            max_turns=2,
            retries=0,
        )

    assert result == {"comments": [], "summary": "done"}
    assert mock_post.call_count == 3
    payloads = [c.kwargs["json"] for c in mock_post.call_args_list]
    assert payloads[0]["tools"] == [
        {"type": "web_search_20250305", "name": "web_search"},
        {
            "type": "web_fetch_20250910",
            "name": "web_fetch",
            "max_content_tokens": 20000,
            "url_sources": {"client_tool_results": {"type": "none"}},
        },
        {
            "name": "lookup_value",
            "description": "Lookup a value.",
            "input_schema": function_tool["parameters"],
            "strict": True,
        },
    ]
    assert payloads[0]["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": schema}}
    assert payloads[0]["cache_control"] == {"type": "ephemeral"}
    assert payloads[0]["system"].startswith("Review.\n\nGuidance:")
    assert [p["tool_choice"] for p in payloads] == [{"type": "auto"}, {"type": "auto"}, {"type": "none"}]
    tool_results = [{"type": "tool_result", "tool_use_id": "toolu_1", "content": '{"found": "abc"}'}]
    if not deferred_search:  # text after tool results would end the turn a deferred search still needs
        tool_results.append({"type": "text", "text": ANY})
    assert payloads[2]["messages"] == [  # one stateless history: pause resumed in place, turns echoed verbatim
        {"role": "user", "content": "review"},
        {"role": "assistant", "content": search},
        {"role": "assistant", "content": tool_turn["content"]},
        {"role": "user", "content": tool_results},
        {"role": "assistant", "content": final["content"]},
    ]
    synthesis = payloads[2]["messages"][3]["content"][-1].get("text", "")  # deferred: tool_choice none alone
    assert ("used all available tool-calling steps" in synthesis) is not deferred_search
    printed = "\n".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)
    assert "turn 2/2, 2 tools (web_search, lookup_value)" in printed
    assert "agent total, 3 turns, 3 tools (2 web_search, lookup_value)" in printed


@patch("requests.post")
def test_get_agent_response_stops_at_cost_budget(mock_post):
    """Test the cost budget aborts rather than synthesizing from incomplete tool evidence."""
    tool_response = MagicMock()
    tool_response.status_code = 200
    tool_response.elapsed.total_seconds.return_value = 1.0
    tool_response.json.return_value = {
        "id": "resp_tool",
        "output": [
            {
                "type": "function_call",
                "call_id": "call_123",
                "name": "lookup_value",
                "arguments": '{"value": "abc"}',
            }
        ],
        "usage": {"input_tokens": 1_000_000, "output_tokens": 0},  # $5.00 for gpt-5.6-sol, over any small budget
    }
    mock_post.return_value = tool_response

    schema = {
        "type": "object",
        "properties": {"comments": {"type": "array"}, "summary": {"type": "string"}},
        "required": ["comments", "summary"],
        "additionalProperties": False,
    }
    tools = [
        {
            "type": "function",
            "name": "lookup_value",
            "description": "Lookup a value.",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            "strict": True,
        }
    ]

    def forbidden_handler(value):
        raise AssertionError("tool handlers must not run once the cost budget is reached")

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"), pytest.raises(
        RuntimeError, match=r"cost budget.*reached"
    ):
        get_agent_response(
            [{"role": "user", "content": "review"}],
            tools=tools,
            tool_handlers={"lookup_value": forbidden_handler},
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            model="gpt-5.6-sol",
            max_turns=8,
            max_cost=1.00,
            retries=0,
        )

    mock_post.assert_called_once()


@patch("requests.post")
def test_get_agent_response_rejects_incomplete_response(mock_post):
    """Test terminal incomplete responses cannot become review evidence."""
    response = MagicMock(status_code=200)
    response.elapsed.total_seconds.return_value = 1.0
    response.json.return_value = {"id": "resp_incomplete", "status": "incomplete", "incomplete_details": "limit"}
    mock_post.return_value = response

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"), pytest.raises(
        RuntimeError, match="ended with limit"
    ):
        get_agent_response([{"role": "user", "content": "review"}], tools=[], tool_handlers={}, retries=0)


@patch("requests.post")
def test_get_response_rejects_incomplete_response(mock_post):
    """Test synchronous Responses completions reject terminal incomplete output."""
    response = MagicMock(status_code=200)
    response.elapsed.total_seconds.return_value = 1.0
    response.json.return_value = {"id": "resp_incomplete", "status": "incomplete", "incomplete_details": "limit"}
    mock_post.return_value = response

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"), pytest.raises(
        RuntimeError, match="ended with limit"
    ):
        get_response([{"role": "user", "content": "summary"}], check_links=False, retries=0)


@patch("requests.post")
def test_get_agent_response_feeds_back_failed_tool(mock_post):
    """Test a failed tool call is returned to the model as tool output instead of aborting the agent run."""
    tool_response = MagicMock(status_code=200)
    tool_response.elapsed.total_seconds.return_value = 1.0
    tool_response.json.return_value = {
        "id": "resp_tool",
        "status": "completed",
        "output": [{"type": "function_call", "call_id": "call_123", "name": "read_file", "arguments": "{}"}],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    final_response = MagicMock(status_code=200)
    final_response.elapsed.total_seconds.return_value = 1.0
    final_response.json.return_value = {
        "id": "resp_final",
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "could not read the file"}]}],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    mock_post.side_effect = [tool_response, final_response]

    def failed_read():
        raise RuntimeError("read failed")

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "test-key"):
        result = get_agent_response(
            [{"role": "user", "content": "review"}], tools=[], tool_handlers={"read_file": failed_read}, retries=0
        )

    assert result == "could not read the file"
    assert mock_post.call_args_list[1].kwargs["json"]["input"] == [
        {
            "type": "function_call_output",
            "call_id": "call_123",
            "output": "Tool read_file failed: RuntimeError: read failed",
        }
    ]


def test_sanitize_ai_text_keeps_cite_words():
    """Citation markers are stripped while ordinary words starting with "cite" are kept."""
    marked = "Done \ue200cite\ue202turn0search1\ue202turn0search3\ue201. See citeturn0news2."
    plain = "The most-cited paper was cited and cites citeable work."
    assert sanitize_ai_text(marked) == "Done . See ."
    assert sanitize_ai_text(plain) == plain
    linked = "[a](https://x.org/p?utm_source=openai) [b](https://x.org/q?id=1&utm_source=openai&v=2)"
    assert sanitize_ai_text(linked) == "[a](https://x.org/p) [b](https://x.org/q?id=1&v=2)"


@pytest.mark.parametrize("current, excluded", [("bug", "Question"), ("question", "Bug")])
def test_get_pr_open_response_filters_labels_and_flags_large_diffs(current, excluded):
    """Test PR-open labels exclude the current label's opposite and a very large diff gets a coverage warning."""
    reply = '```json\n{"summary": "Adds a feature.", "labels": ["Bug", "Question", "enhancement", "Unknown"]}\n```'
    response = MagicMock(status_code=200)
    response.elapsed.total_seconds.return_value = 1.0
    response.json.return_value = {
        "id": "resp_1",
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": reply}]}],
    }
    labels = {"Bug": "Broken", "Question": "Ask", "Enhancement": "New", "duplicate": "Dupe"}
    diff = "+x = 1\n" * (MAX_PROMPT_CHARS // 7 + 1)
    with patch("requests.post", return_value=response) as post, patch(
        "actions.utils.openai_utils.OPENAI_API_KEY", "key"
    ):
        result = get_pr_open_response("org/repo", (diff, ["a.png"]), "Add", "dev", labels, current_labels=[current])

    payload = post.call_args.kwargs["json"]
    prompt = payload["input"][1]["content"]
    assert payload["text"]["format"]["name"] == "pr_open_response"
    assert "- Enhancement: New" in prompt and f"- {excluded}:" not in prompt and "duplicate" not in prompt
    assert result["labels"] == ["Enhancement"]  # the current label, its opposite, and unknown labels are dropped
    assert result["summary"].startswith("**WARNING ⚠️** this PR is very large")
    assert result["skipped_files"] == ["a.png"]


@patch("requests.post")
def test_get_response_retries_broken_links_with_feedback(mock_post):
    """Test broken links are fed back to the model, then salvaged on the final attempt."""
    replies = ["See https://bad.example/a", "Now https://bad.example/b"]
    responses = []
    for text in replies:
        r = MagicMock(status_code=200)
        r.elapsed.total_seconds.return_value = 1.0
        r.json.return_value = {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}
        responses.append(r)
    mock_post.side_effect = responses

    def check_links(text, return_bad=False, replace=False):
        """Report every bad.example link as broken and replace them when asked."""
        return text.replace("https://bad.example/b", "https://good.example") if replace else (False, text.split()[1:])

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "key"), patch(
        "actions.utils.openai_utils.check_links_in_string", side_effect=check_links
    ):
        result = get_response([{"role": "user", "content": "Hi"}], retries=1)

    assert result == "Now https://good.example"
    feedback = mock_post.call_args_list[1].kwargs["json"]["input"][-1]["content"]
    assert feedback.startswith("Broken links in your reply: https://bad.example/a.")


def test_get_response_surfaces_api_errors_and_truncated_structured_output():
    """Test API error bodies reach the raised error and a truncated Claude structured reply fails clearly."""
    error = requests.Response()
    error.status_code, error.reason, error.url, error._content = 400, "Bad Request", "openai", b'{"error": "bad model"}'
    error.elapsed = MagicMock(**{"total_seconds.return_value": 0.1})
    with patch("requests.post", return_value=error), patch(
        "actions.utils.openai_utils.OPENAI_API_KEY", "key"
    ), pytest.raises(requests.exceptions.HTTPError, match="bad model"):
        get_response([{"role": "user", "content": "Hi"}], check_links=False, retries=0)

    truncated = MagicMock(status_code=200)
    truncated.elapsed.total_seconds.return_value = 1.0
    truncated.json.return_value = {"content": [{"type": "text", "text": '{"summ'}], "stop_reason": "max_tokens"}
    text_format = {"format": {"type": "json_schema", "name": "x", "strict": True, "schema": {"type": "object"}}}
    with patch("requests.post", return_value=truncated), patch(
        "actions.utils.openai_utils.ANTHROPIC_API_KEY", "key"
    ), pytest.raises(RuntimeError, match="stopped with max_tokens"):
        get_response([{"role": "user", "content": "Hi"}], text_format=text_format, model=ANTHROPIC_MODEL_DEFAULT)


@patch("requests.post")
def test_get_response_gemini(mock_post):
    """Test Google Gemini REST completion, structured schema, thinking/cache cost telemetry, and stop checks."""
    assert _is_gemini_model("gemini-helium") is True
    assert _is_gemini_model("gemini-4-neon") is True
    assert _is_gemini_model("gpt-6-luna") is False

    ok = MagicMock(status_code=200)
    ok.elapsed.total_seconds.return_value = 1.2
    ok.json.return_value = {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "internal reasoning"},
                        {"text": '{"summary": "Hello from Gemini"}'},
                    ],
                },
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 1000,
            "cachedContentTokenCount": 800,
            "candidatesTokenCount": 20,
            "thoughtsTokenCount": 30,
        },
    }
    mock_post.return_value = ok
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}
    text_format = {"format": {"type": "json_schema", "name": "out", "strict": True, "schema": schema}}

    with patch("actions.utils.openai_utils.GEMINI_API_KEY", "gem-key"), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", None
    ), patch("builtins.print") as mock_print:
        result = get_response(
            [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hi"}],
            text_format=text_format,
            model="gemini-helium",
            reasoning_effort="high",
            check_links=False,
        )

    assert result == {"summary": "Hello from Gemini"}
    url = mock_post.call_args.args[0]
    assert url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-helium:generateContent"
    assert mock_post.call_args.kwargs["headers"]["x-goog-api-key"] == "gem-key"
    payload = mock_post.call_args.kwargs["json"]
    assert payload["systemInstruction"]["parts"][0]["text"].startswith("Be brief.\n\nGuidance:")
    assert payload["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "high"}
    assert payload["generationConfig"]["responseMimeType"] == "application/json"
    assert payload["generationConfig"]["responseJsonSchema"] == schema
    # 200 uncached @ $1.50 + 800 cached @ 5% ($0.075) + 50 output/thinking @ $7.50 = $0.000735 (rounds to $0.00073)
    printed = "\n".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)
    assert "gemini-helium: 1000→50 tokens (80% cached, 30 thinking), $0.00073" in printed

    truncated = MagicMock(status_code=200)
    truncated.elapsed.total_seconds.return_value = 1.0
    truncated.json.return_value = {
        "candidates": [{"content": {"role": "model", "parts": [{"text": '{"summ'}]}, "finishReason": "MAX_TOKENS"}]
    }
    mock_post.return_value = truncated
    with patch("actions.utils.openai_utils.GEMINI_API_KEY", "gem-key"), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", None
    ), pytest.raises(RuntimeError, match="stopped with MAX_TOKENS"):
        get_response([{"role": "user", "content": "Hi"}], text_format=text_format, model="gemini-helium")


@patch("requests.post")
def test_get_agent_response_gemini_tool_loop(mock_post):
    """Gemini agent preserves thoughtSignature parts across tool turns and synthesizes at max_turns."""
    tool_turn = {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "thoughtSignature": "opaque-sig",
                            "functionCall": {"id": "fc_1", "name": "lookup_value", "args": {"value": "abc"}},
                        }
                    ],
                },
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10, "thoughtsTokenCount": 5},
    }
    final = {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": '{"summary": "done"}'}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 150, "candidatesTokenCount": 12},
    }
    responses = []
    for body in (tool_turn, final):
        r = MagicMock(status_code=200)
        r.elapsed.total_seconds.return_value = 1.0
        r.json.return_value = body
        responses.append(r)
    mock_post.side_effect = responses

    function_tool = {
        "type": "function",
        "name": "lookup_value",
        "description": "Lookup a value.",
        "parameters": {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
        "strict": True,
    }
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}

    with patch("actions.utils.openai_utils.GEMINI_API_KEY", "gem-key"), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", None
    ):
        result = get_agent_response(
            [{"role": "user", "content": "review"}],
            tools=[{"type": "web_search"}, function_tool],
            tool_handlers={"lookup_value": lambda value: {"found": value}},
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            model="gemini-4-neon",
            max_turns=1,
            retries=0,
        )

    assert result == {"summary": "done"}
    payloads = [c.kwargs["json"] for c in mock_post.call_args_list]
    assert payloads[0]["generationConfig"]["responseMimeType"] == "application/json"
    assert payloads[0]["generationConfig"]["responseJsonSchema"] == schema
    assert (
        "Unavailable in this run, so never call them: web_search."
        in (payloads[0]["systemInstruction"]["parts"][0]["text"])
    )
    assert payloads[0]["tools"] == [
        {
            "functionDeclarations": [
                {
                    "name": "lookup_value",
                    "description": "Lookup a value.",
                    "parametersJsonSchema": function_tool["parameters"],
                }
            ]
        }
    ]
    assert [p["toolConfig"]["functionCallingConfig"]["mode"] for p in payloads] == ["AUTO", "NONE"]
    assert payloads[1]["contents"][1] == tool_turn["candidates"][0]["content"]  # thoughtSignature preserved verbatim
    assert len(payloads[1]["contents"][2]["parts"]) == 1  # strict 1:1 functionResponse parts (no sibling text part)
    fn_resp = payloads[1]["contents"][2]["parts"][0]["functionResponse"]
    assert fn_resp["id"] == "fc_1" and fn_resp["name"] == "lookup_value"
    assert fn_resp["response"]["output"] == '{"found": "abc"}'
    assert "used all available tool-calling steps" in fn_resp["response"]["note"]

    # Legacy Gemini 2 models fall back to schema prompt instructions when combined with function declarations
    mock_post.reset_mock(side_effect=True)
    mock_post.return_value = responses[1]
    with patch("actions.utils.openai_utils.GEMINI_API_KEY", "gem-key"), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", None
    ):
        assert get_agent_response(
            [{"role": "user", "content": "review"}],
            tools=[function_tool],
            tool_handlers={"lookup_value": lambda value: value},
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            model="gemini-2.5-flash",
            max_turns=1,
            retries=0,
        ) == {"summary": "done"}
    legacy_payload = mock_post.call_args.kwargs["json"]
    assert "responseMimeType" not in legacy_payload["generationConfig"]
    assert "responseJsonSchema" not in legacy_payload["generationConfig"]
    assert "JSON schema" in legacy_payload["systemInstruction"]["parts"][0]["text"]


@patch("requests.post")
def test_openai_compatible_chat_completions_and_tool_loop(mock_post):
    """Custom OPENAI_BASE_URL routes to /chat/completions, injects JSON schema guidance, and preserves reasoning_content."""
    tool_msg = {
        "role": "assistant",
        "content": None,
        "reasoning_content": "checking value",
        "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "lookup_value", "arguments": '{"value": "abc"}'}}
        ],
    }
    turn1 = {
        "id": "chatcmpl-1",
        "status": "ok",  # non-OpenAI proxies may include status; must not trigger OpenAI Responses polling
        "choices": [{"message": tool_msg, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 500, "completion_tokens": 20},
    }
    turn2 = {
        "id": "chatcmpl-2",
        "choices": [{"message": {"role": "assistant", "content": '{"summary": "done"}'}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1200, "completion_tokens": 10},
    }
    responses = []
    for body in (turn1, turn2):
        r = MagicMock(status_code=200)
        r.elapsed.total_seconds.return_value = 0.5
        r.json.return_value = body
        responses.append(r)
    mock_post.side_effect = responses

    function_tool = {
        "type": "function",
        "name": "lookup_value",
        "description": "Lookup a value.",
        "parameters": {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
        "strict": True,
    }
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}

    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "ds-key"), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", "https://api.deepseek.com/v1/"
    ):
        result = get_agent_response(
            [{"role": "system", "content": "Review."}, {"role": "user", "content": "review"}],
            tools=[{"type": "web_search"}, function_tool],
            tool_handlers={"lookup_value": lambda value: {"found": value}},
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            model="deepseek-flash",
            max_turns=1,
            retries=0,
        )

    assert result == {"summary": "done"}
    assert mock_post.call_args_list[0].args[0] == "https://api.deepseek.com/v1/chat/completions"
    payloads = [c.kwargs["json"] for c in mock_post.call_args_list]
    assert payloads[0]["response_format"] == {"type": "json_object"}
    assert "JSON schema" in payloads[0]["messages"][0]["content"]
    assert "Unavailable in this run, so never call them: web_search." in payloads[0]["messages"][0]["content"]
    assert payloads[0]["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "lookup_value",
                "description": "Lookup a value.",
                "parameters": function_tool["parameters"],
            },
        }
    ]
    assert [p["tool_choice"] for p in payloads] == ["auto", "none"]
    assert payloads[1]["messages"][2] == tool_msg  # reasoning_content and tool_calls preserved verbatim
    assert payloads[1]["messages"][3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"found": "abc"}'}

    # OpenRouter prefixed Claude/Gemini model IDs still route to OPENAI_BASE_URL, and refusals report clearly
    mock_post.reset_mock(side_effect=True)
    mock_post.return_value = responses[1]
    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "or-key"), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", "https://openrouter.ai/api/v1"
    ), patch("actions.utils.openai_utils.ANTHROPIC_API_KEY", None):
        assert (
            get_response([{"role": "user", "content": "Hi"}], model="anthropic/claude-opus-5-6", check_links=False)
            == '{"summary": "done"}'
        )
    assert mock_post.call_args.args[0] == "https://openrouter.ai/api/v1/chat/completions"

    refused = MagicMock(status_code=200)
    refused.elapsed.total_seconds.return_value = 0.5
    refused.json.return_value = {
        "choices": [{"message": {"role": "assistant", "content": "", "refusal": "cannot"}, "finish_reason": "stop"}]
    }
    mock_post.return_value = refused
    with patch("actions.utils.openai_utils.OPENAI_API_KEY", "ds-key"), patch(
        "actions.utils.openai_utils.OPENAI_BASE_URL", "https://api.deepseek.com/v1"
    ), pytest.raises(RuntimeError, match="stopped with refusal"):
        get_response(
            [{"role": "user", "content": "Hi"}],
            text_format={"format": {"type": "json_schema", "name": "review", "strict": True, "schema": schema}},
            model="deepseek-flash",
            check_links=False,
        )


def test_should_skip_llm_accepts_gemini_key():
    """Action.should_skip_llm allows runs configured with only GEMINI_API_KEY."""
    from actions.utils.github_utils import Action

    event = object.__new__(Action)
    with patch("actions.utils.openai_utils.OPENAI_API_KEY", None), patch(
        "actions.utils.openai_utils.ANTHROPIC_API_KEY", None
    ):
        with patch("actions.utils.openai_utils.GEMINI_API_KEY", None):
            assert event.should_skip_llm() is True
        with patch("actions.utils.openai_utils.GEMINI_API_KEY", "gem-key"):
            assert event.should_skip_llm() is False
