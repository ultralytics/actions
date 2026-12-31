# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import base64
import json
import subprocess
from datetime import timedelta
from unittest.mock import patch

import pytest
import requests

from actions import review_pr


@pytest.fixture(autouse=True)
def _isolate_review_env(monkeypatch):
    """Isolate reviewer identity env vars and provide an API key so review gates run deterministically."""
    monkeypatch.delenv("GITHUB_USERNAME", raising=False)
    monkeypatch.delenv("INPUTS_GITHUB_USERNAME", raising=False)
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "test-key")


HEAD = "f" * 40  # absent from this checkout, so the review reads files through the GitHub API
DIFF = (
    "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"
    "@@ -1,2 +1,3 @@\n x = 1\n-y = 2\n+y = 3\n+z = 4\n"
    "@@ -10,2 +11,7 @@\n a = 1\n+b = 2\n+c = 3\n+d = 4\n+e = 5\n+f = 6\n+g = 7\n\\ No newline at end of file\n"
    "diff --git a/bun.lock b/bun.lock\n--- a/bun.lock\n+++ b/bun.lock\n@@ -0,0 +1 @@\n+omitted-lock-content\n"
)


def _openai_reply(payload: dict, status: int = 200, text: str = ""):
    """Build a real requests.Response as the OpenAI Responses API would return it."""
    response = requests.Response()
    response.status_code, response.reason, response.url = status, "Bad Request" if status >= 400 else "OK", "openai"
    response._content = text.encode() if text else json.dumps(payload).encode()
    response.elapsed = timedelta(seconds=0.1)
    return response


def _function_call(call_id: str, name: str, **arguments) -> dict:
    """Return a Responses API function_call output item."""
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(arguments)}


def _review_routes(routes, reviews):
    """Register the GitHub routes a review of PR #7 touches."""
    pr = {"number": 7, "state": "open", "title": "Fix y", "body": "Fixes y.", "user": {"login": "contrib"}}
    pr.update(
        base={"sha": "base"}, head={"sha": HEAD, "repo": {"full_name": "org/repo"}}, created_at="2026-03-01T10:00:00Z"
    )
    routes.update(
        {
            ("post", "graphql"): (200, {"data": {"viewer": {"login": "bot"}}}),
            ("get", "repos/org/repo/pulls/7"): (200, pr),
            ("get", f"repos/org/repo/compare/base...{HEAD}"): (200, DIFF),
            ("get", "repos/org/repo/pulls/7/reviews"): (200, reviews),
            ("get", "repos/org/repo/pulls/7/comments"): (
                200,
                [
                    {"id": 5, "pull_request_review_id": 1, "user": {"login": "bot"}, "body": "Retry loop is unbounded"},
                    {"id": 6, "in_reply_to_id": 5, "user": {"login": "contrib"}, "body": "Bounded by the deadline"},
                    {"id": 7, "pull_request_review_id": 1, "user": {"login": "bot"}, "body": "Unreplied stale note"},
                    {"id": 8, "user": {"login": "maintainer"}, "body": "Please keep y"},
                ],
            ),
            ("get", "repos/org/repo/issues/7/comments"): (
                200,
                [
                    {
                        "user": {"login": "contrib"},
                        "author_association": "MEMBER",
                        "created_at": "2026-03-01T11:00:00Z",
                        "body": "Ready",
                    },
                    {"user": {"login": "ci"}, "body": "report" * 10000},
                ],
            ),
            ("get", f"repos/org/repo/contents/app.py?ref={HEAD}"): (200, "x = 1\ny = 3\nz = 4\n"),
            ("get", f"repos/org/repo/contents/module.wasm?ref={HEAD}"): (200, "\x00asm\x01\x00\x00\x00"),
            ("get", f"repos/org/repo/git/trees/{HEAD}?recursive=1"): (
                200,
                {"tree": [{"path": "app.py", "type": "blob"}, {"path": "docs/index.md", "type": "blob"}]},
            ),
            ("post", "repos/org/repo/pulls/7/reviews"): lambda body: (422 if "comments" in body else 200, {}),
            ("delete", "repos/org/repo/pulls/comments/7"): (204, {}),
        }
    )
    return pr


def _main(pr, action="review_requested", reviewer="bot"):
    """Run the review CLI for a pull_request event."""
    review_pr.main(
        token="t",
        event_name="pull_request",
        event_data={
            "action": action,
            "requested_reviewer": {"login": reviewer},
            "repository": {"full_name": "org/repo"},
            "pull_request": pr,
        },
    )


def test_main_review_request_runs_agent_tools_and_posts_body_when_anchors_rejected(github_api, monkeypatch):
    """Test a requested re-review drives the agent's tools, filters findings, and survives rejected inline anchors."""
    routes, calls = github_api
    marker, log = review_pr.REVIEW_MARKER, "finding " * 900
    prior = [  # seven long prior reviews: only the newest fit the prompt budget
        {
            "id": i,
            "state": "COMMENTED",
            "commit_id": "a" * 40,
            "submitted_at": "2026-03-01T10:30:00Z",
            "user": {"login": "bot"},
            "body": f"{marker} {i}\n\n{log}",
        }
        for i in range(1, 8)
    ]
    pr = _review_routes(routes, prior)
    checks = [
        {"name": "tests", "conclusion": "FAILURE", "annotations": {"nodes": [{"path": "app.py", "message": "y != 2"}]}},
        {"name": "preview", "state": "PENDING"},
    ]
    rollup = {"state": "FAILURE", "contexts": {"nodes": checks, "totalCount": len(checks)}}
    routes["post", "graphql"][1]["data"]["repository"] = {"object": {"statusCheckRollup": rollup}}
    comment = {"file": "app.py", "side": "RIGHT", "severity": "MEDIUM", "start_line": None, "suggestion": None}
    findings = [
        {**comment, "line": 3, "start_line": 2, "message": "multi-line fix", "suggestion": "z = 5\nw = 6"},
        {**comment, "line": 13, "start_line": 11, "message": "context start"},  # start_line not an added line
        {**comment, "line": 12, "start_line": 3, "message": "cross-hunk range"},
        {**comment, "line": 17, "start_line": 16, "message": "valid range"},
        *({**comment, "line": n, "message": f"finding {n}"} for n in (2, 14, 15, 16)),
        {**comment, "side": "LEFT", "line": 2, "severity": "SUGGESTION", "message": "lowest, trimmed"},
    ]
    replies = [
        {  # turn 1 is queued in the background, then a poll hits a 503 and a dropped connection before completing
            "id": "resp_1",
            "status": "queued",
        },
        {
            "id": "resp_2",
            "status": "completed",
            "output": [
                {"type": "compaction"},
                _function_call("c1", "read_pr_conversation"),
                _function_call("ci", "read_ci"),
                _function_call("c2", "read_file", path="app.py", start_line=2, end_line=None),
                _function_call("c3", "read_file", path="app.py", start_line=9, end_line=1),
                _function_call("c4", "read_file", path="module.wasm", start_line=None, end_line=None),
                _function_call("c5", "read_diff", path="app.py", start_line=40, end_line=None),
                _function_call("c6", "read_diff", path="missing.py", start_line=None, end_line=None),
                _function_call("c7", "list_files", path_glob="docs/*"),
                _function_call("c8", "list_changed_files", path_glob="*.md"),
                _function_call("locks", "list_changed_files", path_glob="*.lock"),
                _function_call("lock", "read_diff", path="bun.lock", start_line=None, end_line=None),
                _function_call("c9", "search_repo", query="y", path_glob=None),  # dropped without a local checkout
                {"type": "function_call", "call_id": "c10", "name": "read_file", "arguments": "[1]"},
            ],
            "usage": {"input_tokens": 100, "output_tokens": 50, "output_tokens_details": {"reasoning_tokens": 40}},
        },
        {
            "id": "resp_3",
            "output": [
                {
                    "type": "message",
                    "content": [
                        {"type": "output_text", "text": json.dumps({"summary": "Issues.", "comments": findings})}
                    ],
                }
            ],
        },
    ]
    polls = [_openai_reply({}, 503), requests.exceptions.ConnectionError(), _openai_reply(replies[1])]
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    monkeypatch.setattr("actions.utils.openai_utils.REVIEW_MODEL", "gpt-6-luna")
    with patch("requests.post", side_effect=[_openai_reply(replies[0]), _openai_reply(replies[2])]) as post, patch(
        "requests.get", side_effect=polls
    ), patch("time.sleep"):
        _main(pr)

    outputs = {o["call_id"]: o["output"] for o in post.call_args_list[1].kwargs["json"]["input"] if "call_id" in o}
    prompt = post.call_args_list[0].kwargs["json"]["input"][1]["content"]
    assert "PR #7 by @contrib (NONE) 2026-03-01T10:00:00Z" in prompt and "BODY:\nFixes y." in prompt
    for text in (prompt, outputs["c1"]):
        assert "@contrib (MEMBER) 2026-03-01T11:00:00Z: Ready" in text
        assert "Review 7 (commit aaaaaaa, COMMENTED) @bot (NONE) 2026-03-01T10:30:00Z" in text
    for text in (prompt, outputs["ci"]):
        assert "tests: FAILURE" in text and "app.py: y != 2" in text and "preview: PENDING" in text
    assert all(body["variables"]["sha"] == HEAD for _, url, body in calls if url == "graphql" and body["variables"])
    assert "### 5 older review(s) omitted for length" in prompt  # 2 beyond the review limit, 3 beyond the budget
    assert "### 2 older review(s) omitted for length" in outputs["c1"]  # the tool has a larger budget
    assert '"Retry loop is unbounded": Bounded by the deadline' in outputs["c1"]
    assert "@maintainer" in outputs["c1"] and "### PR discussion comments" in outputs["c1"]
    assert outputs["c2"] == "app.py:2-3\n    2: y = 3\n    3: z = 4"
    assert outputs["c3"] == "app.py has no lines in requested range 9-1."
    assert "is skipped because it is binary or too large." in outputs["c4"]
    assert outputs["c5"].startswith("app.py has no diff lines in requested range 40-")
    assert outputs["c6"] == "missing.py is not in the changed-file diff."
    assert outputs["c7"] == "docs/index.md"
    assert "`bun.lock`" in prompt and "omitted-lock-content" not in prompt
    assert outputs["c8"] == "No changed files found."
    assert outputs["locks"] == "bun.lock (diff omitted)"
    assert outputs["lock"] == "bun.lock changed, but its diff was omitted."
    assert outputs["c9"] == "Tool search_repo failed: KeyError: 'Unknown tool: search_repo'"
    assert outputs["c10"] == "Tool read_file failed: TypeError: function call arguments must decode to an object"

    posted = [body for method, url, body in calls if (method, url) == ("post", "repos/org/repo/pulls/7/reviews")]
    assert len(posted) == 2 and "comments" not in posted[1]  # GitHub's 422 on an anchor falls back to the body alone
    anchors = {(c["line"], c["side"]): c for c in posted[0]["comments"]}
    assert len(anchors) == review_pr.MAX_REVIEW_COMMENTS and (2, "LEFT") not in anchors  # lowest severity trimmed
    assert "suggestion" not in anchors[(3, "RIGHT")]["body"] and "start_line" not in anchors[(3, "RIGHT")]
    assert all("start_line" not in anchors[(n, "RIGHT")] for n in (12, 13))
    assert anchors[(17, "RIGHT")]["start_line"] == 16
    assert posted[1]["body"].startswith(f"{review_pr.REVIEW_MARKER} 8") and posted[1]["event"] == "COMMENT"
    assert "inline anchors rejected by GitHub" in posted[1]["body"]
    assert ("delete", "repos/org/repo/pulls/comments/7", None) in calls
    assert ("delete", "repos/org/repo/pulls/comments/5", None) not in calls  # replied comment preserved


def test_review_api_failure_posts_error_summary(github_api, monkeypatch):
    """Test a model API error after one retry posts a non-approving error review instead of failing silently."""
    routes, calls = github_api
    pr = _review_routes(routes, [])
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    monkeypatch.setattr("actions.utils.openai_utils.REVIEW_MODEL", "gpt-6-luna")
    responses = [_openai_reply({}, 503), _openai_reply({}, 400, text='{"error": "bad tool schema"}')]
    with patch("requests.post", side_effect=responses), patch("time.sleep") as sleep:
        _main(pr)

    assert sleep.call_args_list[-1].args == (1,)  # one server-error retry before the 400
    (review,) = [body for method, url, body in calls if (method, url) == ("post", "repos/org/repo/pulls/7/reviews")]
    assert review["event"] == "COMMENT" and "`HTTPError`" in review["body"] and "bad tool schema" not in review["body"]


@pytest.mark.parametrize(
    "action, reviewer, state, author",
    [
        ("review_requested", "someone-else", "open", "contrib"),  # another reviewer was requested
        ("synchronize", "bot", "closed", "contrib"),  # closed PRs are never reviewed
        ("synchronize", "bot", "open", "dependabot[bot]"),  # bot-authored PRs skip automatic review
    ],
)
def test_main_skips_requests_for_others_closed_and_bot_prs(github_api, action, reviewer, state, author):
    """Test the review CLI exits before any write when the request is not for it or the PR is not reviewable."""
    routes, calls = github_api
    pr = _review_routes(routes, [])
    pr.update(state=state, user={"login": author})
    _main(pr, action=action, reviewer=reviewer)
    assert [c for c in calls if c[0] != "get" and c[1] != "graphql"] == []


def test_review_tools_read_local_checkout_safely(tmp_path, monkeypatch):
    """Test local-checkout tools reject escapes and directories, cap search output, and need a query and a PR head."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "many.py").write_text("hit = 1\n" * 250, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "add", "."], check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "x"], check=True)
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    _, handlers = review_pr.build_review_agent_tools(head_sha=head_sha, local_checkout=True)

    for path in ("../outside.py", "pkg"):  # path escapes and directories are not readable files
        assert handlers["read_file"](path=path, start_line=None, end_line=None).endswith(
            "not a readable file at the PR head."
        )
    assert handlers["search_repo"](query="", path_glob=None) == "query is required."
    assert handlers["search_repo"](query="hit", path_glob=None).count("\n") == 199  # capped at 200 matches
    assert review_pr.build_review_agent_tools()[1]["list_files"](path_glob=None).startswith("list_files is unavailable")
    assert handlers["read_file"](path="absent.py", start_line=None, end_line=None).endswith(
        "does not exist at the PR head."
    )


@pytest.mark.parametrize(
    "diff, summary",
    [
        ("", "No changes detected in diff"),
        ("diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n", "No reviewable text changes detected"),
    ],
)
def test_review_without_text_changes_skips_the_model(diff, summary):
    """Test empty and mode-only diffs return a summary without calling the model."""
    with patch("actions.review_pr.get_agent_response") as agent:
        assert review_pr.generate_pr_review("org/repo", (diff, []), "PR", "", head_sha="abc")["summary"].startswith(
            summary
        )
    agent.assert_not_called()


def test_discussion_body_filters_boilerplate_and_compacts_bot_reports():
    """Test discussion filtering decodes Vercel, strips Codecov boilerplate, and drops welcome and CLA noise."""
    projects = [
        {"name": "www", "nextCommitStatus": "DEPLOYED", "previewUrl": "www-git-pr.vercel.app"},
        {"name": "docs", "nextCommitStatus": "PENDING", "previewUrl": "docs-git-pr.vercel.app"},
    ]
    metadata = base64.b64encode(json.dumps({"projects": projects}).encode()).decode()
    body = f"[vc]: #hash=:{metadata}\nVisible"
    vercel = {"login": "vercel[bot]"}

    summary = review_pr._discussion_body({"user": vercel, "body": body})
    assert summary.splitlines()[1:] == ["- www: DEPLOYED https://www-git-pr.vercel.app", "- docs: PENDING"]
    assert review_pr._discussion_body({"user": {"login": "contributor"}, "body": body}) == body
    for bad in ("!!!", "e30=", "W10=", "eyJwcm9qZWN0cyI6IFsxXX0="):  # not JSON, {}, [], {"projects": [1]}
        assert review_pr._discussion_body({"user": vercel, "body": f"[vc]: #hash=:{bad}\nVisible"}) == "Visible"

    # Welcome greeting, CLA status/signatures, and empty/covered Codecov reports are dropped; real notes stay
    bot = {"login": "bot"}
    welcome = "👋 Hello @user, thank you for submitting a `o/r` 🚀 PR! This automated message confirms your contribution was received."
    assert review_pr._discussion_body({"user": bot, "body": welcome}, "bot") == ""
    assert review_pr._discussion_body({"user": bot, "body": "Deployed from abc1234"}, "bot") == "Deployed from abc1234"
    assert (
        review_pr._discussion_body({"user": {"login": "github-actions[bot]"}, "body": "<!-- ultralytics-cla -->\nAll"})
        == ""
    )
    assert (
        review_pr._discussion_body(
            {"user": {"login": "contrib"}, "body": "**I have read the CLA Document and I sign the CLA** ✅"}
        )
        == ""
    )
    mixed = "I have read the CLA Document and I sign the CLA\n\nAlso fixed the retry race."
    assert review_pr._discussion_body({"user": {"login": "contrib"}, "body": mixed}) == mixed
    codecov = {"login": "codecov[bot]"}
    assert (
        review_pr._discussion_body(
            {
                "user": codecov,
                "body": "## [Codecov](https://app.codecov.io/x) Report\nAll modified and coverable lines are covered.",
            }
        )
        == ""
    )
    assert (
        review_pr._discussion_body({"user": codecov, "body": "The author is not an activated member on Codecov."}) == ""
    )
    missing = (
        "## [Codecov](https://app.codecov.io/pr/1?utm_source=github) Report\n"
        "| [a.py](https://app.codecov.io/a) | 50% | [2 Missing](https://app.codecov.io/m) |\n\n"
        ":loudspeaker: Thoughts on this report? [Let us know!](https://github.com/codecov/feedback)"
    )
    assert review_pr._discussion_body({"user": codecov, "body": missing}) == (
        "## Codecov Report\n| a.py | 50% | 2 Missing |"
    )
