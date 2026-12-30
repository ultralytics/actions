# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from unittest.mock import MagicMock, patch

import pytest

from actions.summarize_pr import generate_merge_message, generate_pr_summary, label_fixed_issues, main
from actions.utils import ACTIONS_CREDIT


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


def _pr_event(pr):
    """Return Action kwargs for a closed pull_request event on o/r."""
    return {
        "token": "t",
        "event_name": "pull_request",
        "event_data": {"action": "closed", "repository": {"full_name": "o/r"}, "pull_request": pr},
    }


def test_main_keeps_user_edited_summary_and_skips_credit_without_contributors(github_api, monkeypatch):
    """Test a summary a user edited after the bot wrote it is kept, and a failed contributor query posts nothing."""
    routes, calls = github_api
    pr = {"number": 5, "body": "Fix\n## 🛠️ PR Summary\nUser wording", "merged": True, "labels": []}  # credit dropped
    edits = [
        {"editor": {"login": "bot"}, "diff": f"Fix\n## 🛠️ PR Summary\n{ACTIONS_CREDIT}\nBot wording"},
        {"editor": {"login": "someone"}, "diff": "Fix\n## 🛠️ PR Summary\nUser wording"},
    ]

    def graphql(payload):
        """Answer the viewer and PR edit history queries; fail the contributor query."""
        if "viewer" in payload["query"]:
            return 200, {"data": {"viewer": {"login": "bot"}}}
        if "userContentEdits" in payload["query"]:
            return 200, {"data": {"repository": {"pullRequest": {"userContentEdits": {"nodes": edits}}}}}
        return 502, {}

    routes[("post", "graphql")] = graphql
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    with patch("actions.summarize_pr.get_response") as llm:
        main(**_pr_event(pr))

    llm.assert_not_called()
    assert [method for method, *_ in calls] == ["post", "post", "post"]  # viewer, edits, contributors: no writes


def test_main_readds_a_summary_its_author_removed(github_api, monkeypatch):
    """Test a body with no summary heading at all gets a fresh summary at close, though the bot wrote one before."""
    routes, calls = github_api
    pr = {"number": 5, "title": "Fix", "body": "Fix", "merged": False, "base": {"sha": "base"}, "head": {"sha": "head"}}
    edits = [{"editor": {"login": "bot"}, "diff": f"Fix\n## 🛠️ PR Summary\n{ACTIONS_CREDIT}\nBot wording"}]

    def graphql(payload):
        """Answer the viewer and PR edit history queries."""
        if "viewer" in payload["query"]:
            return 200, {"data": {"viewer": {"login": "bot"}}}
        return 200, {"data": {"repository": {"pullRequest": {"userContentEdits": {"nodes": edits}}}}}

    routes.update(
        {
            ("post", "graphql"): graphql,
            ("get", "repos/o/r/pulls/5"): (200, pr),
            ("get", "repos/o/r/compare/base...head"): (200, "diff --git a/a.py b/a.py\n+x\n"),
            ("patch", "repos/o/r/pulls/5"): (200, {}),
        }
    )
    monkeypatch.delenv("AUTO_FORMAT_SHA", raising=False)
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    with patch("actions.summarize_pr.get_response", return_value="Summary text"):
        main(**_pr_event(pr))

    patches = [payload for method, path, payload in calls if method == "patch"]
    assert patches and patches[0]["body"].startswith("Fix\n\n## 🛠️ PR Summary")


def test_main_skips_opened_prs_and_runs_without_llm_keys(github_api, monkeypatch, capsys):
    """Test PR opens are left to first_interaction and a run without model keys makes no requests."""
    _, calls = github_api
    event = _pr_event({"number": 5})
    main(**dict(event, event_data=dict(event["event_data"], action="opened")))
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", None)
    monkeypatch.setattr("actions.utils.openai_utils.ANTHROPIC_API_KEY", None)
    monkeypatch.setattr("actions.utils.openai_utils.GEMINI_API_KEY", None)
    main(**event)

    assert calls == []
    out = capsys.readouterr().out
    assert "handled by first_interaction.py" in out and "Skipping LLM operations" in out


@pytest.mark.parametrize(
    ("status", "diff", "updated"),
    [
        (404, "", False),  # never summarize without a diff
        (406, "", False),  # over GitHub's diff size limit
        (200, "diff --git a/a.py b/a.py\n" + "+x\n" * 300000, True),  # truncated, so the summary warns
    ],
    ids=["missing", "too-large-for-github", "truncated"],  # keep the 900 KB diff out of test IDs and CI logs
)
def test_main_summarizes_only_retrievable_diffs(github_api, monkeypatch, status, diff, updated):
    """Test the summary is written only for a retrievable diff, compared at this run's auto-format push."""
    routes, calls = github_api
    pr = {"number": 5, "title": "Big", "body": "", "merged": False, "base": {"sha": "base"}, "head": {"sha": "head"}}
    routes.update(
        {
            ("get", "repos/o/r/pulls/5"): (200, dict(pr, body="Description")),
            ("get", "repos/o/r/compare/base...pushed"): (status, diff),
            ("patch", "repos/o/r/pulls/5"): (200, {}),
        }
    )
    monkeypatch.setenv("AUTO_FORMAT_SHA", "pushed")
    monkeypatch.setattr("actions.utils.openai_utils.OPENAI_API_KEY", "key")
    with patch("actions.utils.github_utils.time.sleep"), patch(
        "actions.summarize_pr.get_response", return_value="Summary text"
    ):
        main(**_pr_event(pr))

    patches = [payload for method, path, payload in calls if method == "patch"]
    assert bool(patches) is updated
    if updated:
        assert patches[0]["body"].startswith("Description\n\n## 🛠️ PR Summary")
        assert "**WARNING ⚠️** this PR is very large" in patches[0]["body"]
