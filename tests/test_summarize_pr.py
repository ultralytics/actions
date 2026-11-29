# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from unittest.mock import MagicMock, patch

from actions.summarize_pr import generate_merge_message, generate_pr_summary, label_fixed_issues, main


@patch("actions.summarize_pr.get_response")
def test_generate_pr_summary(mock_get_response):
    """Test generating PR summary with expected formatting."""
    mock_get_response.return_value = "Test PR summary content"
    summary = generate_pr_summary("test/repo", ("diff content", []))

    assert summary.startswith("## 🛠️ PR Summary")
    assert "Test PR summary content" in summary
    mock_get_response.assert_called_once()


@patch("actions.summarize_pr.get_response")
def test_generate_merge_message_requires_pr_impact(mock_get_response):
    """Test merged PR comments name the PR's impact and carry no stock quote, which repeated across merges."""
    mock_get_response.return_value = "Merged response"

    message = generate_merge_message("Improved export reliability", "@testuser", "https://github.com/test/repo/pull/1")

    assert message == "Merged response"
    prompt = mock_get_response.call_args.args[0][1]["content"]
    assert "quote" not in prompt
    assert "concrete impact" in prompt
    assert "Improved export reliability" in prompt


def test_label_fixed_issues_posts_repository_neutral_comment():
    """Test merged-issue responses avoid language, package-manager, and branch assumptions."""
    event = MagicMock(repository="owner/swift-app")
    event.get_pr_contributors.return_value = (
        "@testuser",
        {
            "url": "https://github.com/owner/swift-app/pull/123",
            "title": "Fix launch crash",
            "closingIssuesReferences": {"nodes": [{"number": 7}]},
        },
    )

    summary = "## 🛠️ PR Summary\n\n### 🌟 Summary\nFixed launch handling.\n\n### 📊 Key Changes\n- Safer startup"
    assert label_fixed_issues(event, summary) == "@testuser"
    comment = event.post.call_args_list[1].kwargs["json"]["body"]
    assert "[merged pull request](https://github.com/owner/swift-app/pull/123)" in comment
    assert "documented workflow" in comment
    assert "Fixed launch handling." in comment
    assert all(term not in comment for term in ("pip", "PyPI", "@main"))


def test_main_merged_pr_updates_summary_labels_issues_and_thanks_author(github_api, monkeypatch):
    """Test a merged PR gets a fresh summary, fixed-issue labels and comments, TODO removal, and a thank-you."""
    routes, calls = github_api
    pr = {
        "number": 5,
        "title": "Fix crash",
        "body": "Fixes #9",
        "merged": True,
        "html_url": "https://github.com/o/r/pull/5",
    }
    pr.update(labels=[{"name": "todo"}], base={"sha": "base"}, head={"sha": "head"})
    contributors = {
        "url": pr["html_url"],
        "title": pr["title"],
        "author": {"login": "author", "__typename": "User"},
        "reviews": {"nodes": [{"author": {"login": "reviewer", "__typename": "User"}}]},
        "comments": {"nodes": [{"author": {"login": "ci[bot]", "__typename": "Bot"}}]},
        "commits": {"totalCount": 0, "nodes": []},
        "closingIssuesReferences": {"nodes": [{"number": 9}]},
    }

    def graphql(payload):
        """Answer the viewer, PR edit history, and PR contributor queries."""
        if "viewer" in payload["query"]:
            return 200, {"data": {"viewer": {"login": "bot"}}}
        if "userContentEdits" in payload["query"]:
            return 200, {"data": {"repository": {"pullRequest": {"userContentEdits": {"nodes": []}}}}}
        return 200, {"data": {"repository": {"pullRequest": contributors}}}

    routes.update(
        {
            ("post", "graphql"): graphql,
            ("get", "repos/o/r/pulls/5"): (200, pr),
            ("get", "repos/o/r/compare/base...head"): (200, "diff --git a/a.py b/a.py\n+fix\n"),
            ("patch", "repos/o/r/pulls/5"): (200, {}),
            ("post", "repos/o/r/issues/9/labels"): (200, {}),
            ("post", "repos/o/r/issues/9/comments"): (201, {}),
            ("delete", "repos/o/r/issues/5/labels/TODO"): (200, {}),
            ("post", "repos/o/r/issues/5/comments"): (201, {}),
        }
    )
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    with patch("actions.summarize_pr.get_response", side_effect=["Summary text", "Thanks!"]) as llm:
        main(
            token="t",
            event_name="pull_request",
            event_data={"action": "closed", "repository": {"full_name": "o/r"}, "pull_request": pr},
        )

    writes = [(method, path) for method, path, _ in calls if method != "get" and path != "graphql"]
    assert writes == [
        ("patch", "repos/o/r/pulls/5"),
        ("post", "repos/o/r/issues/9/labels"),
        ("post", "repos/o/r/issues/9/comments"),
        ("delete", "repos/o/r/issues/5/labels/TODO"),
        ("post", "repos/o/r/issues/5/comments"),
    ]
    assert calls[-1][2] == {"body": "Thanks!"}
    assert "@author with contributions from @reviewer" in llm.call_args.args[0][1]["content"]
