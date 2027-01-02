# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import subprocess
from unittest.mock import MagicMock, patch

import pytest
import requests

from actions import first_interaction, review_pr
from actions.first_interaction import get_event_content, get_first_interaction_response, get_pr_first_comment_template

REAL_GIT = review_pr.Action.git  # before the github_api fixture replaces it


def test_pr_first_comment_preserves_contributor_guidance():
    """Test PR acknowledgments retain the complete contributor checklist and links."""
    comment = get_pr_first_comment_template("owner/repo", "contributor")

    assert comment.count("- ✅") == 7
    assert "[Continuous Integration (CI)](https://docs.ultralytics.com/help/CI)" in comment
    assert "[Contributor License Agreement](https://docs.ultralytics.com/help/CLA)" in comment
    assert "[Contributing Guide](https://docs.ultralytics.com/help/contributing)" in comment
    assert "Bruce Lee" in comment


def test_get_event_content_issue():
    """Test extracting content from issue event."""
    # Create mock event
    mock_event = MagicMock()
    mock_event.event_name = "issues"
    mock_event.event_data = {
        "action": "opened",
        "issue": {
            "number": 123,
            "node_id": "node123",
            "title": "Test Issue",
            "body": "Issue description",
            "user": {"login": "testuser"},
        },
    }

    number, node_id, title, body, username, issue_type, action = get_event_content(mock_event)

    assert number == 123
    assert node_id == "node123"
    assert title == "Test Issue"
    assert body == "Issue description"
    assert username == "testuser"
    assert issue_type == "issue"
    assert action == "opened"


def test_get_event_content_pr():
    """Test extracting content from PR event."""
    # Create mock event
    mock_event = MagicMock()
    mock_event.event_name = "pull_request"
    mock_event.event_data = {
        "action": "opened",
        "pull_request": {
            "number": 456,
            "node_id": "node456",
            "title": "Test PR",
            "body": "PR description",
            "user": {"login": "testuser"},
        },
    }

    number, node_id, title, body, username, issue_type, action = get_event_content(mock_event)

    assert number == 456
    assert node_id == "node456"
    assert title == "Test PR"
    assert body == "PR description"
    assert username == "testuser"
    assert issue_type == "pull request"
    assert action == "opened"
    mock_event.get_repo_data.assert_not_called()


@patch("actions.first_interaction.review_pr.run_review")
@patch("actions.first_interaction.get_pr_open_response")
@patch("actions.first_interaction.get_event_content")
@patch("actions.first_interaction.Action")
def test_open_pr_review_description(mock_action, mock_content, mock_response, mock_review):
    """Test automatic reviews run with the author's body, parallel for members and after label checks for outsiders."""
    body = "PR description\n\nDeleted: superseded registry entries."
    mock_content.return_value = (456, "node456", "Old title", "Old body", "testuser", "pull request", "opened")
    mock_response.return_value = {"summary": "Generated summary", "labels": []}
    event = mock_action.return_value
    event.should_skip_llm.return_value = False
    event.should_skip_pr_author.return_value = False
    event.paginate.return_value = []
    event.pr = {"title": "Test PR", "body": body, "state": "open", "head": {"sha": "a" * 40}}
    event.get_pr_diff.return_value = ("diff", [])

    first_interaction.main()

    mock_review.assert_called_once_with(event, "Test PR", body)

    mock_review.reset_mock()
    mock_response.side_effect = RuntimeError("summary failed")
    with pytest.raises(RuntimeError, match="summary failed"):
        first_interaction.main()
    mock_review.assert_called_once_with(event, "Test PR", body)  # member reviews run in parallel with summary

    mock_response.side_effect = None
    mock_response.return_value["labels"] = ["Alert"]
    event.is_org_member.return_value = False
    mock_review.reset_mock()
    first_interaction.main()
    mock_review.assert_not_called()  # an outside PR waits for its labels, and a flagged one gets no review

    mock_review.reset_mock()
    event.pr["state"] = "closed"  # closed by its author before the task ran: no summary, labels, greeting or review
    first_interaction.main()
    mock_review.assert_not_called()


@patch("actions.first_interaction.check_links_in_string", return_value="Thank you for your issue")
@patch("actions.first_interaction.get_response")
def test_get_first_interaction_response(mock_get_response, mock_check_links):
    """Test labels and first response share one structured model call."""
    mock_get_response.return_value = {
        "labels": ["BUG", "not-a-label"],
        "first_comment": "Thank you for your issue",
    }

    mock_event = MagicMock()
    mock_event.repository = "test/repo"

    response = get_first_interaction_response(
        event=mock_event,
        issue_type="issue",
        title="Test Issue",
        body="Issue description",
        username="testuser",
        available_labels={"bug": "Something is broken"},
        current_labels=[],
        repository_context="A test repository; primary language: Rust",
    )

    assert response == {"labels": ["bug"], "first_comment": "Thank you for your issue"}
    mock_get_response.assert_called_once()
    mock_check_links.assert_called_once_with("Thank you for your issue", replace=True)
    assert mock_get_response.call_args.kwargs["text_format"]["format"]["type"] == "json_schema"
    prompt = mock_get_response.call_args.args[0][1]["content"]
    assert "primary language: Rust" in prompt
    assert "never assume Python, pip, PyPI" in prompt


@patch("actions.review_pr._read_head_file", return_value=None)
@patch("actions.review_pr._verified_local_checkout", return_value=True)
@patch("actions.review_pr.get_agent_response")
def test_generate_pr_review_uses_synchronous_response(
    mock_get_agent_response, mock_checkout, mock_read, tmp_path, monkeypatch
):
    """Test PR reviews avoid background polling for code diffs."""
    monkeypatch.chdir(tmp_path)
    mock_get_agent_response.return_value = {"comments": [], "summary": "LGTM"}
    mock_event = MagicMock()
    mock_event.repository = "ultralytics/actions"
    mock_event.pr = {"number": 1, "head": {"sha": "headsha"}}
    mock_event.graphql_request.side_effect = requests.ReadTimeout
    api_response = MagicMock(status_code=200, text="")
    api_response.json.return_value = {"head": {"sha": "headsha"}}
    mock_event.get.return_value = api_response
    diff = """diff --git a/test.py b/test.py
--- a/test.py
+++ b/test.py
@@ -1 +1 @@
-old = True
+old = False
"""

    body_with_summary = f"Author notes.\n\n## 🛠️ PR Summary\n\n{first_interaction.ACTIONS_CREDIT}\n\nStale summary"
    review = review_pr.generate_pr_review(
        "ultralytics/actions", (diff, []), "Test PR", body_with_summary, event=mock_event
    )

    assert review["summary"] == "LGTM"
    mock_get_agent_response.assert_called_once()
    kwargs = mock_get_agent_response.call_args.kwargs
    assert "background" not in kwargs
    assert kwargs["tools"][0]["type"] == "web_search"
    assert "filters" not in kwargs["tools"][0]
    assert {tool.get("name") for tool in kwargs["tools"] if tool.get("type") == "function"} == {
        "list_changed_files",
        "list_files",
        "read_ci",
        "read_diff",
        "read_file",
        "search_repo",
    }
    assert kwargs["max_turns"] == review_pr.MAX_AGENT_TURNS
    assert kwargs["max_cost"] == review_pr.REVIEW_COST_SOFT_LIMIT
    assert kwargs["reasoning_effort"] == "high"
    user_prompt = mock_get_agent_response.call_args.args[0][1]["content"]
    assert "Author notes." in user_prompt and "Stale summary" not in user_prompt
    assert "FULL FILE CONTENTS" not in user_prompt
    assert "CI for headsha is unavailable" in user_prompt
    system_prompt = mock_get_agent_response.call_args.args[0][0]["content"]
    assert "Do not flag package or version availability based on web search" in system_prompt
    assert "Never approve any added file larger than 1 MB" in system_prompt


def test_review_agent_search_scans_local_checkout_only(tmp_path, monkeypatch):
    """Test repo search scans the local checkout without escaping it and is dropped without a checkout."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "secret.py").write_text("secret = True\n", encoding="utf-8")
    (tmp_path / "patterns.py").write_text("literal = '(a+)+$'\n", encoding="utf-8")
    (tmp_path / "large.json").write_text("x" * 500_001, encoding="utf-8")
    workflow = tmp_path / ".github" / "workflows" / "format.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("workflow = True\n", encoding="utf-8")
    outside = tmp_path.parent / "outside_secret.py"
    outside.write_text("outside_secret = True\n", encoding="utf-8")
    (tmp_path / "linked_secret.py").symlink_to(outside)

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "add", "."], check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "Fixture"], check=True
    )
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    (tmp_path / "secret.py").write_text("uncommitted = True\n", encoding="utf-8")
    assert review_pr._verified_local_checkout(head_sha)
    tools, handlers = review_pr.build_review_agent_tools(head_sha=head_sha, local_checkout=True)

    assert "search_repo" in {t.get("name") for t in tools}
    assert "1: secret = True" in handlers["read_file"](path="secret.py", start_line=None, end_line=None)
    assert "is not a readable file at the PR head" in handlers["read_file"](
        path="linked_secret.py", start_line=None, end_line=None
    )
    assert "secret.py" in handlers["list_files"](path_glob=None).splitlines()
    assert ".github/workflows/format.yml" in handlers["list_files"](path_glob=".github/**").splitlines()
    assert "secret.py:1:secret = True" in handlers["search_repo"](query="secret = True", path_glob=None)
    assert "No matches found." == handlers["search_repo"](query="secret.*True", path_glob=None)
    assert "patterns.py:1:literal = '(a+)+$'" in handlers["search_repo"](query="(a+)+$", path_glob=None)
    assert "too large" in handlers["read_file"](path="large.json", start_line=None, end_line=None)
    assert ".github/workflows/format.yml:1:workflow = True" in handlers["search_repo"](
        query="workflow = True", path_glob=".github/**"
    )
    assert "No matches found." == handlers["search_repo"](query="outside_secret = True", path_glob=None)

    tools, handlers = review_pr.build_review_agent_tools(local_checkout=False)
    assert "search_repo" not in handlers
    assert "search_repo" not in {t.get("name") for t in tools}


def test_pr_head_sha_prefers_live_value():
    """Test head SHA resolution requires the live PR value."""
    event = MagicMock()
    event.repository = "org/repo"
    event.pr = {"number": 5, "head": {"sha": "old"}}
    live = MagicMock(status_code=200)
    live.json.return_value = {"head": {"sha": "new"}}
    event.get.return_value = live
    assert review_pr.Action.get_pr_head_sha(event) == "new"
    event.get.return_value = MagicMock(status_code=500)
    assert review_pr.Action.get_pr_head_sha(event) is None


@pytest.mark.parametrize(
    "description, merged, expected",
    [
        ("In progress (formatted)", False, {"new.py", "fake.py", "after.py"}),
        ("In progress (formatted)", True, {"new.py", "fake.py", "after.py", "main.py"}),
        ("In progress", False, {"new.py", "fake.py", "after.py", "main.py", "app.py"}),
    ],
)
def test_pr_diff_covers_what_people_changed(github_api, monkeypatch, tmp_path, description, merged, expected):
    """Test a real history's diff leaves out what only the App formatted, never a copied message's or a merge's undo."""
    routes, calls = github_api

    def git(*args):
        """Run Git in the test repository."""
        user = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
        return subprocess.run(
            ["git", "-C", tmp_path, *user, *args], check=True, stdout=subprocess.PIPE, text=True
        ).stdout

    def commit(message, *names):
        """Append a line to each file, commit and return the commit."""
        for name in names:
            with open(tmp_path / name, "a") as f:
                f.write(f"{message}\n" * (30 if message == "base" else 3))
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD").strip()

    git("init", "-q", "-b", "main")
    git("config", "uploadpack.allowFilter", "true")
    (tmp_path / "dist").mkdir()
    base = commit("base", "old.py", "after.py", "main.py", "app.py", "dist/client.js")
    git("checkout", "-qb", "pr")
    git("mv", "old.py", "new.py")
    commit("open", "dist/client.js")
    commit("Auto-format by https://x", "fake.py")
    formatted = commit("Auto-format by https://x", "new.py", "after.py", "main.py", "app.py")
    head = commit("more", "after.py")
    if merged:
        git("checkout", "-q", "main")
        base = commit("fix", "main.py")
        git("checkout", "-q", "pr")
        git("merge", "-q", "-s", "ours", "-m", "merge", "main")
        head = git("rev-parse", "HEAD").strip()

    pr = {"number": 1, "base": {"sha": base}, "head": {"sha": head}}
    routes["get", "repos/org/repo/pulls/1"] = (200, pr)
    routes["get", f"repos/org/repo/commits/{formatted}/statuses"] = (200, [{"description": description}])
    routes["get", f"repos/org/repo/compare/{base}...{head}?per_page=1&page=2"] = (
        200,
        {
            "merge_base_commit": {"sha": git("merge-base", base, head).strip()},
            "ahead_by": int(git("rev-list", "--count", f"{base}..{head}")),
        },
    )
    monkeypatch.setattr(review_pr.Action, "git", REAL_GIT)
    event = review_pr.Action(token="t", event_data={"repository": {"full_name": "org/repo"}, "pull_request": pr})
    event.git("remote", "set-url", "origin", tmp_path.as_uri())
    text, skipped = event.get_pr_diff()
    count = len(calls)
    assert event.get_pr_diff() == (text, skipped) and len(calls) == count  # cached
    assert set(review_pr.parse_diff_files(text)[0]) == expected
    assert skipped == ["dist/client.js"] and event._added_files == ["fake.py"]


def test_post_review_summary_numbers_reviews_and_logs_findings():
    """Test review publication is required and re-reviews are numbered with a findings log that outlives them."""
    event = MagicMock()
    event.repository = "org/repo"
    event.pr = {"number": 7}
    event.get_pr_head_sha.return_value = "abc"

    review_pr.post_review_summary(event, {"head_sha": "abc", "summary": "LGTM", "comments": []})

    assert event.post.call_args.kwargs["hard"] is True
    assert event.post.call_args.kwargs["json"]["body"].startswith(f"{review_pr.REVIEW_MARKER}\n")  # first: no number

    comment = {"file": "a.py", "line": 3, "side": "RIGHT", "severity": "HIGH", "message": "retry loop never exits"}
    review_pr.post_review_summary(
        event, {"head_sha": "abc", "summary": "Fix", "comments": [comment]}, {"total_reviews": 2}
    )

    body = event.post.call_args.kwargs["json"]["body"]
    assert body.startswith(f"{review_pr.REVIEW_MARKER} 3")
    assert "**HIGH** `a.py:3` retry loop never exits" in body


def test_load_review_history():
    """Test loading history separates replies from other discussion and leaves the PR unchanged."""
    event = MagicMock()
    event.repository = "org/repo"
    event.pr = {"number": 7}
    event.get_username.return_value = "review-bot"
    event.paginate.side_effect = [
        [
            {
                "id": 1,
                "state": "APPROVED",
                "commit_id": "a" * 40,
                "body": f"{review_pr.REVIEW_MARKER} 1\n\nRetry loop needs a bound",
                "user": {"login": "review-bot"},
            },
            {
                "id": 2,
                "state": "COMMENTED",
                "commit_id": "b" * 40,
                "body": f"{review_pr.REVIEW_MARKER} 2\n\nBound is correct now",
                "user": {"login": "review-bot"},
            },
            {"id": 3, "state": "APPROVED", "body": "Human review", "user": {"login": "human"}},
            {"id": 6, "state": "COMMENTED", "body": "Other automation", "user": {"login": "review-bot"}},
        ],
        [
            {
                "id": 4,
                "pull_request_review_id": 1,
                "user": {"login": "review-bot"},
                "path": "a.py",
                "line": 3,
                "body": "⚠️ **HIGH**: retry loop never exits",
            },
            {"id": 5, "pull_request_review_id": 6, "user": {"login": "review-bot"}},
            {
                "id": 8,
                "pull_request_review_id": 3,
                "in_reply_to_id": 4,
                "user": {"login": "human"},
                "path": "a.py",
                "line": 3,
                "body": "intentional, the caller times out",
                "author_association": "MEMBER",
            },
            {
                "id": 9,
                "pull_request_review_id": 3,
                "user": {"login": "human"},
                "path": "b.py",
                "line": 9,
                "body": "unrelated comment on someone else's review",
            },
        ],
        [],
    ]

    history = review_pr.load_review_history(event)

    assert [r["number"] for r in history["reviews"]] == [1, 2]
    assert history["reviews"][1]["commit"] == "b" * 40
    assert history["reviews"][1]["body"] == "Bound is correct now"
    assert history["replies"] == [
        '- a.py:3 @human (MEMBER) on "⚠️ **HIGH**: retry loop never exits": intentional, the caller times out'
    ]
    assert history["others"] == [
        "- review (APPROVED) @human (NONE): Human review",
        "- b.py:9 @human (NONE): unrelated comment on someone else's review",
    ]
    event.put.assert_not_called()
    event.delete.assert_not_called()


def test_limit_diff_shortens_long_files_and_long_lists():
    """Test one huge file never crowds out the others, and a PR of any size is shortened instead of refused."""
    small, long, wide = (f"diff --git a/{n} b/{n}\n" + "+x\n" * 9 for n in ("a.py", "long.py", "wide.json"))
    long, wide = long + "+x\n" * 5000, wide + "+" + "x" * 90000 + "\n"
    assert review_pr.limit_diff(small, 10**6) == (small, False)

    text, cut = review_pr.limit_diff(long + wide + small, 10**6)
    assert cut and text.count("rest of this file not shown") == 2 and text.endswith(small) and len(text) < 5000
    text, cut = review_pr.limit_diff(small * 1700, 10**6)
    assert cut and text == small * 300
    text, cut = review_pr.limit_diff(small * 300, 1000)
    assert cut and len(text) <= 1000 and small in text


def test_incomplete_review_evidence_cannot_approve():
    """Test an unavailable diff produces a comment and a shortened one a warning."""
    event = MagicMock()
    event.repository = "org/repo"
    event.pr = {"number": 7, "head": {"repo": {"full_name": "org/repo"}}}  # same-repository: only the guards comment
    event.get_pr_head_sha.return_value = "abc"

    error = review_pr.generate_pr_review("org/repo", ("ERROR: UNABLE TO RETRIEVE DIFF.", []), "PR", "", event, "abc")
    review_pr.post_review_summary(event, error)
    assert event.post.call_args.kwargs["json"]["event"] == "COMMENT"

    clean = {"head_sha": "abc", "summary": "LGTM", "approve": True, "comments": [], "diff_files": {"a": {}}}
    review_pr.post_review_summary(event, dict(clean, diff_truncated=True))  # the session could read the rest
    assert event.post.call_args.kwargs["json"]["event"] == "APPROVE"
    assert "**Large PR**" in event.post.call_args.kwargs["json"]["body"]

    binary_review = review_pr.generate_pr_review("org/repo", ("", ["image.png"]), "PR", "", event, "abc")
    review_pr.post_review_summary(event, binary_review)
    assert event.post.call_args.kwargs["json"]["event"] == "COMMENT"

    with pytest.raises(KeyError):
        review_pr.post_review_summary(event, {"summary": "stale result", "comments": []})

    review_pr.post_review_summary(event, dict(clean, diff_files={}))
    assert event.post.call_args.kwargs["json"]["event"] == "COMMENT"

    # A push during review generation posts against the reviewed commit instead of approving or failing the job
    event.get_pr_head_sha.return_value = "def"
    review_pr.post_review_summary(event, clean)
    assert event.post.call_args.kwargs["json"]["event"] == "COMMENT"
    assert event.post.call_args.kwargs["json"]["commit_id"] == "abc"

    # A clean review approves a same-repository PR but only comments on a fork PR, whose premise a maintainer judges
    event.get_pr_head_sha.return_value = "abc"
    for head_repo, expected in (("org/repo", "APPROVE"), ("fork/repo", "COMMENT")):
        event.pr = {"number": 7, "head": {"repo": {"full_name": head_repo}}}
        review_pr.post_review_summary(event, clean)
        assert event.post.call_args.kwargs["json"]["event"] == expected

    event.pr = {"number": 7, "head": {"repo": {"full_name": "org/repo"}}}
    review_pr.post_review_summary(event, dict(clean, approve=False))
    assert event.post.call_args.kwargs["json"]["event"] == "COMMENT"


@pytest.mark.parametrize(
    "head_repo, live_sha, changes, dismissed, deleted",
    [
        ("org/repo", "abc", {}, ["7"], ["1", "2"]),  # a clean re-review keeps the approval of the same commit
        ("fork/repo", "abc", {}, ["7"], ["1", "2"]),
        ("org/repo", "abc", {"approve": False}, ["7", "8"], ["1"]),  # open findings on the same commit stay
        ("org/repo", "abc", {"summary": review_pr.ERROR_MARKER}, ["7"], []),
        ("org/repo", "old", {"approve": False}, ["8"], []),  # a late review keeps the live head's approval
        ("org/repo", None, {}, [], []),  # an unavailable head outdates nothing
    ],
)
def test_review_retires_only_superseded_decisions(head_repo, live_sha, changes, dismissed, deleted):
    """Test re-reviews keep valid approvals, open findings and replied threads, and retire the rest."""
    event = MagicMock(repository="org/repo", pr={"number": 7, "head": {"repo": {"full_name": head_repo}}})
    event.get_pr_head_sha.return_value = live_sha
    event.paginate.return_value = [
        {"id": 1, "pull_request_review_id": 7, "commit_id": "abc", "original_commit_id": "old"},
        {"id": 2, "pull_request_review_id": 8, "commit_id": "abc", "original_commit_id": "abc"},
        {"id": 3, "pull_request_review_id": 7, "commit_id": "abc", "original_commit_id": "old"},
        {"id": 4, "pull_request_review_id": 9, "in_reply_to_id": 3},  # arrived during the review
    ]
    reviews = [{"id": 7, "commit": "old", "state": "APPROVED"}, {"id": 8, "commit": "abc", "state": "APPROVED"}]
    review = {"head_sha": "abc", "summary": "LGTM", "approve": True, "comments": [], "diff_files": {"a": {}}}

    review_pr.post_review_summary(event, {**review, **changes}, {"reviews": reviews, "inline_ids": {1, 2, 3}})

    assert event.post.call_args.kwargs["json"]["event"] == "COMMENT"
    assert [call.args[0].split("/")[-2] for call in event.put.call_args_list] == dismissed
    assert [call.args[0].split("/")[-1] for call in event.delete.call_args_list] == deleted


def test_rejected_dismissal_of_active_approval_fails():
    """Test a rejected dismissal raises while the superseded approval is still active."""
    event = MagicMock(repository="org/repo", pr={"number": 7})
    event.put.return_value = MagicMock(status_code=422, **{"raise_for_status.side_effect": RuntimeError})
    event.get.return_value.json.return_value = {"state": "APPROVED"}
    history = {"reviews": [{"id": 7, "commit": "old", "state": "APPROVED"}]}
    with pytest.raises(RuntimeError):
        review_pr.post_review_summary(event, {"head_sha": "abc", "summary": "Fix"}, history)


def test_review_agent_tools_read_pr_head_via_api(tmp_path, monkeypatch):
    """Test review tools serve PR-head content via the GitHub API regardless of local checkout."""
    monkeypatch.chdir(tmp_path)
    event = MagicMock()
    event.repository = "org/repo"
    event.headers = {"Authorization": "Bearer x"}
    file_response = MagicMock(status_code=200, text="import torch\ntorch.zeros(1)\n")
    missing_response = MagicMock(status_code=404)
    tree_response = MagicMock(status_code=200)
    tree_response.json.return_value = {
        "tree": [{"path": "tests/test_python.py", "type": "blob"}, {"path": "docs", "type": "tree"}]
    }

    def fake_get(url, **kwargs):
        if "/git/trees/" in url:
            return tree_response
        if "missing.py" in url:
            return missing_response
        return MagicMock(status_code=500) if "flaky.py" in url else file_response

    event.get.side_effect = fake_get

    _, handlers = review_pr.build_review_agent_tools({}, "", event, "a" * 40, local_checkout=False)

    excerpt = handlers["read_file"](path="package-lock.json", start_line=1, end_line=1)
    assert "1: import torch" in excerpt
    assert handlers["read_file"](path="missing.py", start_line=None, end_line=None).endswith(
        "does not exist at the PR head."
    )
    with pytest.raises(RuntimeError):  # transient API errors must not read as "file missing"
        handlers["read_file"](path="flaky.py", start_line=None, end_line=None)

    tree_response.status_code = 500
    with pytest.raises(RuntimeError, match="list_files failed: HTTP 500"):
        handlers["list_files"](path_glob=None)
    tree_response.status_code = 200
    assert handlers["list_files"](path_glob=None).splitlines() == ["tests/test_python.py"]


@patch("actions.review_pr._fetch_head_file")
def test_get_repo_guidelines_fetches_pr_head(mock_fetch):
    """Test guidelines prefer AGENTS.md over every other file and fall back only when it does not exist."""
    files = {"CLAUDE.md": "Other rules", "AGENTS.md": "Be nice", "CONTRIBUTING.md": "Onboarding"}
    mock_fetch.side_effect = lambda event, sha, path: files.get(path)
    section = review_pr.get_repo_guidelines(event=MagicMock(), head_sha="abc")
    assert (
        "AGENTS.md" in section and "Be nice" in section and "Other rules" not in section and "Onboarding" not in section
    )
    del files["AGENTS.md"]
    assert "Other rules" in review_pr.get_repo_guidelines(event=MagicMock(), head_sha="abc")
    del files["CLAUDE.md"]
    fallback = review_pr.get_repo_guidelines(event=MagicMock(), head_sha="abc")
    assert "CONTRIBUTING.md" in fallback and "Onboarding" in fallback
    assert review_pr.get_repo_guidelines(event=None, head_sha="abc") == ""


def test_review_agent_tools_can_list_and_read_changed_file_diffs():
    """Test PR diff tools let the agent inspect every changed file on demand."""
    diff = "diff --git a/early.py b/early.py\n--- a/early.py\n+++ b/early.py\n@@ -1 +1 @@\n-old = True\n+old = False\ndiff --git a/nested/late.py b/nested/late.py\n--- a/nested/late.py\n+++ b/nested/late.py\n@@ -10 +10 @@\n-value = 1\n+value = 2"
    diff_files, augmented_diff = review_pr.parse_diff_files(diff)
    _, handlers = review_pr.build_review_agent_tools(diff_files, augmented_diff)

    changed_files = handlers["list_changed_files"](path_glob=None)
    assert "early.py (+1/-1)" in changed_files
    assert "nested/late.py (+1/-1)" in changed_files
    assert handlers["list_changed_files"](path_glob="nested/**") == "nested/late.py (+1/-1)"
    late_diff = handlers["read_diff"](path="nested/late.py", start_line=None, end_line=None)
    assert "R   10 +value = 2" in late_diff
    assert "L   10 -value = 1" in late_diff


def test_main_pr_open_summarizes_labels_greets_and_reviews(github_api, monkeypatch):
    """Test a PR open runs summary, labels, greeting, and a review that supersedes the bot's prior review end to end."""
    diff = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,3 @@\n x = 1\n-y = 2\n+y = 3\n+z = 4\n"
    pr = {
        "number": 7,
        "state": "open",
        "title": "Fix y",
        "body": "Fixes y.",
        "labels": [],
        "user": {"login": "contrib"},
    }
    head = "f" * 40  # absent from this checkout, so the review reads files through the API
    pr.update(base={"sha": "base"}, head={"sha": head, "repo": {"full_name": "fork/repo"}})
    prior = f"{review_pr.REVIEW_MARKER}\n\nOld finding"
    routes, calls = github_api
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    routes.update(
        {
            ("post", "graphql"): (200, {"data": {"viewer": {"login": "bot"}}}),
            ("get", "repos/org/repo/labels"): (200, [{"name": "bug", "description": "Broken"}, {"name": "docs"}]),
            ("get", "repos/org/repo/pulls/7"): (200, pr),
            ("get", f"repos/org/repo/compare/base...{head}"): (200, diff),
            ("post", "repos/org/repo/issues/7/labels"): (200, {}),
            ("patch", "repos/org/repo/pulls/7"): (200, {}),
            ("post", "repos/org/repo/issues/7/comments"): (201, {}),
            ("get", "repos/org/repo/issues/7/comments"): (200, []),
            ("get", "repos/org/repo/pulls/7/reviews"): (
                200,
                [{"id": 1, "state": "APPROVED", "commit_id": "a" * 40, "body": prior, "user": {"login": "bot"}}],
            ),
            ("get", "repos/org/repo/pulls/7/comments"): (200, [{"id": 4, "pull_request_review_id": 1}]),
            ("put", "repos/org/repo/pulls/7/reviews/1/dismissals"): (422, {}),  # already dismissed during the review
            ("get", "repos/org/repo/pulls/7/reviews/1"): (200, {"state": "DISMISSED"}),
            ("post", "repos/org/repo/pulls/7/reviews"): (200, {}),
            ("delete", "repos/org/repo/pulls/comments/4"): (204, {}),
        },
    )
    comment = {"file": "app.py", "line": 2, "side": "RIGHT", "severity": "MEDIUM", "start_line": None}
    comments = [
        {**comment, "message": "y should stay 2", "suggestion": "y = 2"},
        {**comment, "message": "duplicate", "suggestion": None},
        {**comment, "file": "other.py", "message": "not in diff", "suggestion": None},
        {**comment, "line": 99, "message": "line not in diff", "suggestion": None},
        {**comment, "side": "LEFT", "message": "old value", "suggestion": "y = 4"},
        {**comment, "line": 3, "start_line": 3, "message": "bad range", "suggestion": None},
    ]
    with patch("actions.utils.openai_utils.get_response") as llm, patch(
        "actions.review_pr.get_agent_response"
    ) as agent:
        llm.return_value = {"summary": "Changes y.", "labels": ["BUG", "Alert"]}
        agent.return_value = {"summary": "One issue.", "comments": comments}
        first_interaction.main(
            token="t",
            event_name="pull_request",
            event_data={
                "action": "opened",
                "repository": {"full_name": "org/repo", "language": "Python"},
                "pull_request": pr,
            },
        )

    writes = [(method, url, body) for method, url, body in calls if method != "get" and url != "graphql"]
    assert writes[:3] == [
        (
            "patch",
            "repos/org/repo/pulls/7",
            {
                "body": (
                    f"Fixes y.\n\n{first_interaction.SUMMARY_MARKER}\n\n{first_interaction.ACTIONS_CREDIT} "
                    f"<sub>· Opening revision [`{head[:7]}`](https://github.com/org/repo/commit/{head})</sub>\n\nChanges y."
                )
            },
        ),
        ("post", "repos/org/repo/issues/7/labels", {"labels": ["bug"]}),  # unknown and unoffered labels dropped
        (
            "post",
            "repos/org/repo/issues/7/comments",
            {"body": first_interaction.get_pr_first_comment_template("org/repo", "contrib")},
        ),
    ]
    assert [(method, url) for method, url, _ in writes[3:]] == [
        ("post", "repos/org/repo/pulls/7/reviews"),
        ("put", "repos/org/repo/pulls/7/reviews/1/dismissals"),
        ("delete", "repos/org/repo/pulls/comments/4"),
    ]
    review = writes[3][2]
    assert review["event"] == "COMMENT" and review["commit_id"] == head
    assert review["body"].startswith(f"{review_pr.REVIEW_MARKER} 2")
    assert [(c["path"], c["line"], c["side"]) for c in review["comments"]] == [
        ("app.py", 2, "RIGHT"),
        ("app.py", 2, "LEFT"),
        ("app.py", 3, "RIGHT"),
    ]
    assert "```suggestion\ny = 2\n```" in review["comments"][0]["body"]
    assert "suggestion" not in review["comments"][1]["body"]  # GitHub rejects suggestions on removed lines


@pytest.mark.parametrize("issue_type", ["issues", "discussion"])
def test_main_alert_hides_and_locks_non_member_content(github_api, monkeypatch, issue_type):
    """Test an Alert label from the model rewrites, closes, locks, and blocks for issues and discussions."""
    item = {"number": 3, "node_id": "N", "title": "spam", "body": "buy now", "user": {"login": "spammer"}}
    key = "issue" if issue_type == "issues" else "discussion"
    labels = {"data": {"repository": {"labels": {"nodes": [{"name": "Alert", "id": "L1"}]}}}}
    routes, calls = github_api
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    routes.update(
        {
            ("post", "graphql"): (200, labels),
            ("get", "repos/org/repo/labels"): (200, [{"name": "Alert", "description": "Spam", "node_id": "L1"}]),
            ("post", "repos/org/repo/issues/3/labels"): (200, {}),
            ("patch", "repos/org/repo/issues/3"): (200, {}),
            ("put", "repos/org/repo/issues/3/lock"): (200, {}),
            ("put", "orgs/org/blocks/spammer"): (204, {}),
        },
    )
    monkeypatch.setattr("actions.first_interaction.BLOCK_USER", True)
    with patch("actions.first_interaction.get_response", return_value={"labels": ["Alert"], "first_comment": "Hi"}):
        first_interaction.main(
            token="t",
            event_name=issue_type,
            event_data={"action": "opened", "repository": {"full_name": "org/repo"}, key: item},
        )

    writes = [(method, url) for method, url, body in calls if method != "get"]
    if issue_type == "issues":
        assert writes[1:] == [
            ("post", "repos/org/repo/issues/3/labels"),
            ("patch", "repos/org/repo/issues/3"),  # title and body replaced
            ("patch", "repos/org/repo/issues/3"),  # closed
            ("put", "repos/org/repo/issues/3/lock"),
            ("put", "orgs/org/blocks/spammer"),
        ]
    else:
        mutations = [body for method, url, body in calls if url == "graphql" and "mutation" in body["query"]]
        assert len(mutations) == 4  # label, update, close, and lock run as GraphQL mutations
        assert writes[-1] == ("put", "orgs/org/blocks/spammer")
    assert not any(url.endswith("/comments") for _, url in writes)  # flagged content gets no greeting
