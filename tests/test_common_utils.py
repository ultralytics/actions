# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from unittest.mock import MagicMock, patch

import requests

from actions.utils import common_utils
from actions.utils.common_utils import (
    allow_redirect,
    brave_search,
    check_links_in_string,
    clean_url,
    format_skipped_files_dropdown,
    format_skipped_files_note,
    is_url,
    remove_html_comments,
    should_skip_file,
)


def test_remove_html_comments():
    """Test removing HTML comments from strings."""
    test_str = "Before <!-- Comment --> After"
    assert remove_html_comments(test_str) == "Before  After"

    # Multiline comment
    test_str = "Before\n<!-- Comment\nline 2\nline 3 -->\nAfter"
    assert remove_html_comments(test_str) == "Before\n\nAfter"

    # No comments
    test_str = "No comments here"
    assert remove_html_comments(test_str) == "No comments here"


def test_clean_url():
    """Test cleaning URL strings."""
    # Test removing quotes and trailing characters
    assert clean_url('"https://example.com"') == "https://example.com"
    assert clean_url("'https://example.com'") == "https://example.com"
    assert clean_url("https://example.com.") == "https://example.com"
    assert clean_url("https://example.com,") == "https://example.com"

    # Test git URLs
    assert clean_url("git+https://github.com/user/repo.git@main") == "https://github.com/user/repo"


def test_allow_redirect():
    """Test allowing URL redirects based on rules."""
    # Should not allow - start ignores
    assert not allow_redirect("https://youtu.be/xyz", "https://youtube.com")

    # Should not allow - git clone URLs
    assert not allow_redirect("https://github.com/ultralytics/ultralytics.git", "https://github.com/ultralytics/yolo")

    # Should not allow - end ignores
    assert not allow_redirect("https://example.com", "https://example.com/404")

    # Empty end URL
    assert not allow_redirect("https://example.com", "")

    # Should allow - GitHub subdomains are not git clone URLs
    assert allow_redirect("https://docs.github.com/en/old", "https://docs.github.com/en/new")
    assert allow_redirect("https://gist.github.com/user/abc", "https://gist.github.com/user/def")

    # Destinations unsafe to bake in, unless the start URL already has the same shape
    assert not allow_redirect("https://hf.test/m/w.pt", "https://cdn.hf.test/w.pt?Expires=9&Signature=ab")  # signed
    assert not allow_redirect("https://x.box.com/s/w.whl", "https://public.boxcloud.com/d/1/b1!x/download")  # expiring
    assert not allow_redirect("https://youtube.test/ultralytics", "https://consent.youtube.test/m")  # consent wall
    assert not allow_redirect("https://platform.test/deploy", "https://platform.test/signin?next=%2Fdeploy")  # auth
    assert not allow_redirect("https://notion.test/page", "https://app.notion.test/p?session_sync_attempted=1")
    assert not allow_redirect("https://nvidia.test/tensorrt", "https://nvidia.test/en-us/tensorrt")  # locale
    assert not allow_redirect("https://help.test/guide/x", "https://help.test/en-euro/guide/x")  # geo locale
    assert not allow_redirect("https://www.dell.test", "https://www.dell.test/fr-fr")  # locale ending the URL
    assert allow_redirect("https://docs.test/en-gb/old", "https://docs.test/en-gb/new")  # already localized
    assert not allow_redirect("https://blog.test/post", "https://blog.test/post?utm_source=copy_link")  # tracking
    assert allow_redirect("https://blog.test/post?ref=a", "https://blog.test/post-v2?ref=a")  # already tracked
    assert not allow_redirect("https://docs.test/reference/auth", "https://docs.test/reference/auth/auth/key")
    assert allow_redirect("https://docs.test/reference/sdk/sdk/v1", "https://docs.test/reference/sdk/sdk/v2")
    assert allow_redirect("https://github.test/acme/old", "https://github.test/acme/acme")  # owner/repo
    assert not allow_redirect("https://coral.test/projects/x", "https://gweb-coral.uc.r.appspot.com/projects/x")


@patch("requests.get")
def test_brave_search(mock_get):
    """Test Brave search API integration."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "web": {"results": [{"url": "https://example.com"}, {"url": "https://example.org"}]}
    }
    mock_get.return_value = mock_response

    results = brave_search("test query", "test-api-key", count=2)
    assert results == ["https://example.com", "https://example.org"]
    mock_get.assert_called_once()


def test_brave_search_skips_without_key_and_survives_outages(capsys):
    """Test Brave search needs a key, truncates long queries, and returns no results when the API is unreachable."""
    assert brave_search("query", None) is None
    with patch("requests.get", side_effect=requests.ConnectionError("down")) as get:
        assert brave_search("x" * 500, "key") == []
    assert get.call_args.args[0].count("x") == 400
    out = capsys.readouterr().out
    assert "exceed limit of 400 characters" in out and "Brave search failed: down" in out


def test_skipped_files_notes_cap_long_lists():
    """Test skipped-file notes list a capped number of files and count the rest."""
    files = ["a.lock", "b.lock", "c.lock"]
    assert format_skipped_files_dropdown(files, max_files=2).endswith(
        "- `a.lock`\n- `b.lock`\n- ... and 1 more\n</details>\n"
    )
    assert format_skipped_files_note(files, max_files=2).endswith("`a.lock`, `b.lock` and 1 more")


def test_should_skip_file_filters_generated_and_keeps_reviewable_sources():
    """Test skip patterns exclude build dirs, lockfiles, source maps, and binaries without hiding source files."""
    for path in (
        ".next/server/app.js",
        "apps/web/.turbo/cache.json",
        "ios/Pods/Foo/Bar.swift",
        "target/debug/app",
        "playwright-report/index.html",
        "tools/go.sum",
        "ios/Package.resolved",
        "bun.lockb",
        "web/app.js.map",
        "tsconfig.tsbuildinfo",
        "api/service.pb.go",
        "lib/model.g.dart",
        "lib/state.freezed.dart",
        "src-tauri/icons/icon.icns",
        "pkg/module.wasm",
        "data/MNISTtrain.mat",
        "weights/model.gguf",
        "weights/model.engine",
    ):
        assert should_skip_file(path), f"expected {path} to be skipped"
    for path in (
        "openapi.json",
        "openapi.sha256",
        "App.xcodeproj/project.pbxproj",
        "src/world-map.ts",
        "actions/summarize_pr.py",
        "apps/www/lib/sitemap.ts",
    ):
        assert not should_skip_file(path), f"expected {path} to remain reviewable"


class _Response:
    """Minimal requests.Response stand-in for a finished request."""

    def __init__(self, status_code, url, history=()):
        self.status_code, self.url, self.history = status_code, url, list(history)

    def close(self):
        """Release the connection."""


def test_is_url_classifies_ignored_malformed_private_and_flaky_urls(monkeypatch):
    """Test is_url's verdicts for ignored, malformed, private GitHub, timed-out, and transiently failing URLs."""
    monkeypatch.setattr("actions.utils.common_utils.URL_IGNORE_LIST", {"localhost"})
    monkeypatch.setattr("actions.utils.common_utils.time.sleep", lambda s: None)
    monkeypatch.setattr("socket.getaddrinfo", lambda host, port: [])
    statuses = {
        "https://github.com/org/private": 404,
        "https://github.com/org/public": 200,
        "https://github.com/org/down": requests.ConnectionError(),
    }

    class Session:
        """Serve HEAD and GET from fixed status codes, raising for configured errors."""

        def __init__(self, status=200, error=None):
            self.status, self.error, self.calls = status, error, 0

        def head(self, url, **kwargs):
            self.calls += 1
            if self.error:
                raise self.error
            if isinstance(statuses.get(url), Exception):
                raise statuses[url]
            if url in statuses:
                return _Response(statuses[url], url)
            return _Response(self.status, url)

        get = head

    assert is_url("http://localhost:8000/docs") is True
    assert is_url("https://nodot/page") is False
    assert is_url(None) is False  # unexpected input is treated as a bad URL
    assert is_url("https://site.test/x", session=Session(error=requests.exceptions.InvalidURL())) is False
    assert is_url("https://site.test/x", session=Session(error=requests.ConnectTimeout()), max_attempts=1) is None

    private = "https://github.com/org/private/blob/main/a.py"
    assert is_url(private, session=Session(404)) is True  # a private repository's pages look missing
    assert "https://github.com/org/private" in common_utils.URL_IGNORE_LIST
    assert is_url("https://github.com/org/public/blob/main/gone.py", session=Session(404)) is False
    assert is_url("https://github.com/org/down/blob/main/a.py", session=Session(404)) is None

    flaky = Session(503)
    assert is_url("https://site.test/x", session=flaky, max_attempts=2) is None
    assert flaky.calls == 4  # HEAD and GET on each attempt
    with patch("requests.head", side_effect=requests.ConnectTimeout()) as head:
        assert is_url("https://site.test/x", max_attempts=1) is None
    assert "User-Agent" in head.call_args.kwargs["headers"]


def test_check_links_in_string_replaces_redirects_and_reports_dead_links(monkeypatch, capsys):
    """Test live redirected links are rewritten to their target and dead links without a search key are reported."""
    monkeypatch.setattr("actions.utils.common_utils.LIVE_URLS", {})
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    routes = {
        "https://old.test/page": _Response(200, "https://new.test/page", history=["https://old.test/page"]),
        "https://dead.test/page": _Response(404, "https://dead.test/page"),
    }
    monkeypatch.setattr("requests.Session.head", lambda self, url, **kwargs: routes[url])
    monkeypatch.setattr("requests.Session.get", lambda self, url, **kwargs: routes[url])

    text = check_links_in_string("[Old](https://old.test/page) and [Dead](https://dead.test/page).", replace=True)

    assert text == "[Old](https://new.test/page) and Dead."
    out = capsys.readouterr().out
    assert "replaced 1 links" in out and "errors found in URLs ['https://dead.test/page']" in out
