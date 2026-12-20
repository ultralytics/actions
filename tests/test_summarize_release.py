# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import subprocess
from unittest.mock import MagicMock, patch

import pytest

from actions.summarize_release import (
    create_github_release,
    generate_release_summary,
    get_actual_previous_tag,
    get_new_contributors,
    get_prs_between_tags,
    get_release_diff,
    main,
)
from actions.utils import Action


def test_get_release_diff():
    """Test retrieving diff between tags."""
    mock_event = MagicMock()
    mock_event.repository = "test/repo"
    mock_event.headers_diff = {"Accept": "application/vnd.github.v3.diff"}

    # Mock response
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.text = "diff content"
    mock_event.get.return_value = mock_response

    diff = get_release_diff(mock_event, "v1.0.0", "v1.1.0")

    assert diff == ("diff content", [])
    mock_event.get.assert_called_once_with(
        "https://api.github.com/repos/test/repo/compare/v1.0.0...v1.1.0", headers=mock_event.headers_diff
    )


def test_get_prs_between_tags():
    """Keep associated and referenced PRs in compare order when they merge in the same second."""
    event = Action(event_data={"repository": {"full_name": "test/repo"}}, verbose=False)
    commits = [
        {"sha": "abc", "commit": {"message": "Fix bug"}},
        {"sha": "def", "commit": {"message": "Release (Test/Repo#123), see other/repo#789"}},
    ]
    pr = {
        "number": 124,
        "title": "Fix bug",
        "body": "Fix",
        "user": {"login": "user1"},
        "html_url": "url",
        "merged_at": "2023-01-01T12:00:00Z",
        "merge_commit_sha": "abc",
    }
    responses = [
        MagicMock(status_code=200, json=lambda: {"commits": commits}),
        MagicMock(status_code=200, json=lambda: [pr]),
        MagicMock(status_code=403),
        MagicMock(status_code=200, json=lambda: dict(pr, number=123, merge_commit_sha="def", user=None)),
    ]
    with patch.object(event.session, "get", side_effect=responses) as get:
        prs = get_prs_between_tags(event, "v1.0.0", "v1.1.0")

    assert [(pr["number"], pr["author"]) for pr in prs] == [(124, "user1"), (123, "ghost")]
    assert get.call_args.args[0].endswith("/pulls/123")


def test_get_prs_between_tags_api_failure():
    """Test API failure returns empty list."""
    event = Action(event_data={"repository": {"full_name": "test/repo"}}, verbose=False)
    with patch.object(event.session, "get", return_value=MagicMock(status_code=404)):
        assert get_prs_between_tags(event, "v1.0.0", "v1.1.0") == []


def test_get_prs_between_tags_missing_commits():
    """Test missing commits data returns empty list."""
    event = Action(event_data={"repository": {"full_name": "test/repo"}}, verbose=False)
    with patch.object(
        event.session, "get", return_value=MagicMock(status_code=200, json=lambda: {"message": "No commits"})
    ):
        assert get_prs_between_tags(event, "v1.0.0", "v1.1.0") == []


def test_get_prs_between_tags_empty_commits():
    """Test empty commits list returns empty list."""
    event = Action(event_data={"repository": {"full_name": "test/repo"}}, verbose=False)
    with patch.object(event.session, "get", return_value=MagicMock(status_code=200, json=lambda: {"commits": []})):
        assert get_prs_between_tags(event, "v1.0.0", "v1.1.0") == []


@patch("actions.summarize_release.get_response")
def test_generate_release_summary(mock_get_response):
    """Test generating release summary."""
    mock_get_response.return_value = "Release summary content"

    mock_event = MagicMock()
    mock_event.repository = "test/repo"

    # Create test data with matching author for new contributor
    test_prs = [
        {
            "number": 123,
            "title": "Fix bug",
            "body": "Fixes a bug",
            "author": "newuser",  # Match the contributor name
            "html_url": "https://github.com/test/repo/pull/123",
            "merged_at": "2023-01-01T12:00:00Z",
        }
    ]

    # Mock new contributors function
    with patch("actions.summarize_release.get_new_contributors", return_value=["newuser"]):
        summary = generate_release_summary(
            event=mock_event,
            diff=("diff content", ["generated/client.py"]),
            prs=test_prs,
            latest_tag="v1.1.0",
            previous_tag="v1.0.0",
        )

    assert "Release summary content" in summary
    assert "What's Changed" in summary
    assert "https://github.com/test/repo/compare/v1.0.0...v1.1.0" in summary
    assert "generated/client.py" in mock_get_response.call_args.args[0][1]["content"]
    mock_get_response.assert_called_once()


def test_create_github_release():
    """Test creating GitHub release."""
    mock_event = MagicMock()
    mock_event.repository = "test/repo"
    mock_event.post.return_value.status_code = 201

    create_github_release(event=mock_event, tag_name="v1.1.0", name="Version 1.1.0", body="Release notes")

    mock_event.post.assert_called_once_with(
        "https://api.github.com/repos/test/repo/releases",
        json={
            "tag_name": "v1.1.0",
            "name": "Version 1.1.0",
            "body": "Release notes",
            "draft": False,
            "prerelease": False,
        },
    )
    mock_event.get.assert_not_called()


@patch("actions.summarize_release.time.sleep")
def test_create_github_release_retries_server_error(mock_sleep):
    """Test a 5xx release POST is retried and the release is verified when the retry reports a duplicate."""
    mock_event = MagicMock()
    mock_event.repository = "test/repo"
    mock_event.post.side_effect = [MagicMock(status_code=500), MagicMock(status_code=422)]

    create_github_release(event=mock_event, tag_name="v1.1.0", name="Version 1.1.0", body="Release notes")

    assert mock_event.post.call_count == 2
    mock_sleep.assert_called_once_with(30)
    mock_event.get.assert_called_once_with("https://api.github.com/repos/test/repo/releases/tags/v1.1.0", hard=True)


@patch("actions.summarize_release.time.sleep")
def test_main_publishes_release_with_prs_and_new_contributors(mock_sleep, github_api, monkeypatch):
    """Test the release CLI lists merged PRs, credits first-time contributors, and publishes the release."""
    routes, calls = github_api
    pr = {"number": 3, "title": "Add feature", "body": "Adds it", "user": {"login": "dev"}, "merged_at": "2026-01-01"}
    pr.update(merge_commit_sha="c1", html_url="https://github.com/o/r/pull/3")
    search = "search/issues?q=repo:o/r+author:dev+is:pr+is:merged+merged:<2026-01-01&per_page=1"
    routes.update(
        {
            ("get", "repos/o/r/compare/v1.0.0...v1.1.0"): (
                200,
                {"commits": [{"sha": "c1", "commit": {"message": "Add (#3)"}}]},
            ),
            ("get", "repos/o/r/commits/c1/pulls"): (200, [pr]),
            ("get", search): (200, {"total_count": 0, "items": []}),
            ("post", "repos/o/r/releases"): (201, {}),
        }
    )
    monkeypatch.setattr("actions.summarize_release.CURRENT_TAG", "v1.1.0")
    monkeypatch.setattr("actions.summarize_release.PREVIOUS_TAG", "v1.0.0")
    with patch("actions.summarize_release.get_response", return_value="## 🌟 Summary"):
        main(token="t", event_name="push", event_data={"repository": {"full_name": "o/r"}})

    release = calls[-1][2]
    assert calls[-1][:2] == ("post", "repos/o/r/releases")
    assert release["tag_name"] == "v1.1.0" and release["name"].startswith("v1.1.0 - ")
    assert "* Add feature by @dev in https://github.com/o/r/pull/3" in release["body"]
    assert "* @dev made their first contribution in https://github.com/o/r/pull/3" in release["body"]


def test_get_prs_between_tags_finds_prs_promoted_through_a_squash(github_api):
    """Test a PR referenced only by a promotion squash is listed, while one already shipped by an older tag is not."""
    routes, _ = github_api
    pr = {"title": "T", "body": "<!-- hidden -->Body", "html_url": "u", "base": {"sha": "b"}, "head": {"sha": "h"}}
    promotion = dict(pr, number=10, user={"login": "lead"}, merged_at="2026-01-03", merge_commit_sha="m10")
    feature = dict(pr, number=7, user={"login": "dev"}, merged_at="2026-01-01", merge_commit_sha="d7")
    shipped = dict(pr, number=6, user={"login": "dev"}, merged_at="2025-12-01", merge_commit_sha="d6")
    m = "Promote dev to main (#10)\n\n* Feature (#7)\n* Old fix (#6)"
    routes.update(
        {
            ("get", "repos/o/r/compare/v1...v2"): (200, {"commits": [{"sha": "m10", "commit": {"message": m}}]}),
            ("get", "repos/o/r/commits/m10/pulls"): (200, [promotion]),
            ("get", "repos/o/r/pulls/7"): (200, feature),
            ("get", "repos/o/r/pulls/6"): (200, shipped),
            ("get", "repos/o/r/compare/v1...d7"): (200, {"status": "ahead"}),
            ("get", "repos/o/r/compare/v1...d6"): (200, {"status": "behind"}),
            ("get", "repos/o/r/compare/b...h"): (200, {"commits": [{"sha": "d7"}, {"sha": "d6"}]}),
        }
    )
    event = Action(token="t", event_data={"repository": {"full_name": "o/r"}}, verbose=False)

    prs = get_prs_between_tags(event, "v1", "v2")

    assert [(p["number"], p["author"], p["body"]) for p in prs] == [(7, "dev", "Body"), (10, "lead", "Body")]


@patch("actions.summarize_release.time.sleep")
def test_get_new_contributors_checks_each_author_once_and_stops_at_rate_limit(mock_sleep, github_api):
    """Test repeat authors are searched once, failed searches are skipped, and a rate limit ends the check."""
    routes, calls = github_api
    search = "search/issues?q=repo:o/r+author:{}+is:pr+is:merged+merged:<2026-01-01&per_page=1"
    routes.update(
        {
            ("get", search.format("new")): (200, {"total_count": 0, "items": []}),
            ("get", search.format("old")): (200, {"total_count": 1, "items": [{"number": 99}]}),
            ("get", search.format("flaky")): (500, {}),
            ("get", search.format("limited")): (403, {}),
        }
    )
    authors = ["new", "new", "ghost", "old", "flaky", "limited", "never"]
    prs = [{"number": i + 1, "author": a, "merged_at": "2026-01-01"} for i, a in enumerate(authors)]
    event = Action(token="t", event_data={"repository": {"full_name": "o/r"}}, verbose=False)

    assert get_new_contributors(event, prs) == {"new"}
    assert [path.split("author:")[1].split("+")[0] for _, path, _ in calls] == ["new", "old", "flaky", "limited"]


def _git(*args, cwd):
    """Run a git command in cwd with a fixed identity."""
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True
    )


def test_get_actual_previous_tag_falls_back_to_first_commit_then_head(tmp_path, monkeypatch):
    """Test the previous tag comes from git, then the first commit for a first release, then HEAD~1 outside a repo."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))  # never find an enclosing repository
    assert get_actual_previous_tag("v2") == "HEAD~1"  # not a git repository

    _git("init", "-q", cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "first", cwd=tmp_path)
    first = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert get_actual_previous_tag("v2") == first

    _git("tag", "v1", cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "second", cwd=tmp_path)
    _git("tag", "v2", cwd=tmp_path)
    assert get_actual_previous_tag("v2") == "v1"


def test_main_requires_current_tag(monkeypatch):
    """Test the release CLI refuses to run without a tag to publish."""
    monkeypatch.setattr("actions.summarize_release.CURRENT_TAG", None)
    with pytest.raises(ValueError, match="required environment variables"):
        main(token="t", event_name="push", event_data={"repository": {"full_name": "o/r"}})


def test_main_publishes_fallback_release_when_tag_compare_prs_and_summary_fail(github_api, monkeypatch, tmp_path):
    """Test an unusable PREVIOUS_TAG falls back to git, and PR or summary failures still publish the release."""
    routes, calls = github_api
    monkeypatch.chdir(tmp_path)
    _git("init", "-q", cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "v1 release", cwd=tmp_path)
    _git("tag", "v1", cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "Ship v2", cwd=tmp_path)
    routes.update(
        {
            ("get", "repos/o/r/compare/v1...v2"): (200, {"commits": [{"sha": "c1", "commit": {"message": "x"}}]}),
            ("get", "repos/o/r/commits/c1/pulls"): (200, [{"number": 1, "merged_at": "2026-01-01"}]),  # malformed
            ("post", "repos/o/r/releases"): (201, {}),
        }
    )
    monkeypatch.setattr("actions.summarize_release.CURRENT_TAG", "v2")
    monkeypatch.setattr("actions.summarize_release.PREVIOUS_TAG", "deleted-tag")
    with patch("actions.summarize_release.get_response", side_effect=RuntimeError("model outage")):
        main(token="t", event_name="push", event_data={"repository": {"full_name": "o/r"}})

    assert ("get", "repos/o/r/compare/deleted-tag...v2", None) in calls
    assert calls[-1] == (
        "post",
        "repos/o/r/releases",
        {
            "tag_name": "v2",
            "name": "v2 - Ship v2",
            "body": "Failed to generate summary.",
            "draft": False,
            "prerelease": False,
        },
    )
