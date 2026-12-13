# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import json
import sys
from unittest.mock import MagicMock, patch

import pytest
import requests

from actions import __version__
from actions.utils import ACTIONS_CREDIT, Action, check_pubdev_version, check_pypi_version, ultralytics_actions_info


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_check_pypi_version():
    """Test check_pypi_version reads this repo's dynamic version and compares it with PyPI."""
    response = MagicMock(status_code=200, **{"json.return_value": {"info": {"version": "0.0.1"}}})
    with patch("requests.get", return_value=response) as mock_get:
        local_version, online_version, publish = check_pypi_version()

    mock_get.assert_called_once_with("https://pypi.org/pypi/ultralytics-actions/json", timeout=30)
    assert (local_version, online_version, publish) == (__version__, "0.0.1", False)


@pytest.mark.parametrize(
    ("local", "status", "remote", "publish"),
    [
        ("1.2.3", 404, None, True),  # first release
        ("1.2.4", 200, "1.2.3", True),
        ("1.2.6", 200, "1.2.3", False),  # skipped versions
        ("1.3.0", 200, "1.2.3", True),
        ("2.0.0", 200, "1.2.3", True),
        ("2.1.0", 200, "1.2.3", False),
        ("1.2", 200, None, False),  # invalid local version is never published
    ],
)
def test_check_pubdev_version(tmp_path, local, status, remote, publish):
    """Test pub.dev release gating publishes only first releases and single semver steps."""
    pubspec = tmp_path / "pubspec.yaml"
    pubspec.write_text(f"name: pkg\nversion: {local}\n")
    response = MagicMock(status_code=status, **{"json.return_value": {"latest": {"version": remote}}})
    with patch("requests.get", return_value=response):
        assert check_pubdev_version(pubspec) == (local, remote, publish)


def test_action_init():
    """Test Action class initialization with default values."""
    with patch.dict("os.environ", {"GITHUB_TOKEN": "test-token", "GITHUB_EVENT_NAME": "push"}), patch(
        "actions.utils.github_utils.Action._load_event_data",
        return_value={"repository": {"full_name": "test/repo"}},
    ):
        action = Action()
        assert action.token == "test-token"
        assert action.event_name == "push"
        assert action.repository == "test/repo"


def test_action_request_methods():
    """Test Action HTTP request methods."""
    with patch("requests.Session.get") as mock_get:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.elapsed.total_seconds.return_value = 0.3
        mock_get.return_value = mock_response

        action = Action(token="test-token")
        response = action.get("https://api.github.com/test")

        assert response == mock_response
        mock_get.assert_called_once()


def test_action_paginate_walks_every_page():
    """Test paginate follows pages until a short one and returns the full collection."""
    with patch("requests.Session.get") as mock_get:
        pages = [
            MagicMock(status_code=200, **{"json.return_value": page, "elapsed.total_seconds.return_value": 0.1})
            for page in ([{"i": i} for i in range(100)], [{"i": 100}])
        ]
        mock_get.side_effect = pages

        items = Action(token="test-token").paginate("https://api.github.com/test")

        assert len(items) == 101
        assert [call.kwargs["params"]["page"] for call in mock_get.call_args_list] == [1, 2]


def test_get_pr_contributors_excludes_bots():
    """Test PR contributor credit excludes bot commit users, which GitHub types as User, and replayed base commits."""
    action = Action(
        token="test-token",
        event_data={"repository": {"full_name": "test/repo"}, "pull_request": {"number": 123}},
    )
    data = {
        "author": {"login": "pr-author", "__typename": "User"},
        "reviews": {"nodes": []},
        "comments": {"nodes": []},
        "commits": {
            "totalCount": 2,
            "nodes": [
                {
                    "commit": {
                        "message": "Fix it (#123)\n\nDetails",
                        "author": {"user": {"login": "github-actions[bot]"}},
                        "committer": {"user": {"login": "teammate"}},
                    }
                },
                {  # another PR's squash commit replayed from the base branch credits no one
                    "commit": {
                        "message": "Unrelated main change (#99)",
                        "author": {"user": {"login": "uninvolved"}},
                        "committer": {"user": {"login": "maintainer"}},
                    }
                },
            ],
        },
    }
    pr_response = MagicMock(
        status_code=200,
        json=lambda: {"data": {"repository": {"pullRequest": data}}},
    )

    with patch.object(action, "post", return_value=pr_response), patch.object(
        action, "get_username", return_value="actions-user"
    ):
        pr_credit, _ = action.get_pr_contributors()

    assert pr_credit == "@pr-author with contributions from @teammate"


def test_load_event_data():
    """Test loading event data from file."""
    with patch("pathlib.Path.exists", return_value=True), patch(
        "pathlib.Path.read_text", return_value='{"test": "data"}'
    ):
        action = Action()
        data = action._load_event_data("fake_path")
        assert data == {"test": "data"}


def test_ultralytics_actions_info(tmp_path, monkeypatch, capsys):
    """Test the ultralytics-actions-info CLI prints the event, repository, and PR details."""
    event = {
        "action": "created",
        "repository": {"full_name": "org/repo", "private": True},
        "pull_request": {"number": 5, "head": {"ref": "fix", "repo": {"full_name": "fork/repo"}}, "base": {"sha": "b"}},
        "discussion": {"node_id": "D1", "number": 2},
    }
    (tmp_path / "event.json").write_text(json.dumps(event))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "discussion")

    ultralytics_actions_info()

    out = capsys.readouterr().out
    assert f"Ultralytics Actions {__version__} Information" in out
    for value in ("org/repo", "fork/repo", "github.event.discussion.node_id", "D1"):
        assert value in out


def _action(**event):
    """Return an Action for repository o/r with extra event data."""
    return Action(
        token="t",
        event_name=event.pop("event_name", "issues"),
        event_data={"repository": {"full_name": "o/r"}, **event},
    )


def test_request_errors_hard_failures_and_pagination_cap(github_api, capsys):
    """Test failed requests print GitHub's error details, hard requests raise, and pagination stops at 10,000 items."""
    routes, calls = github_api
    routes[("post", "repos/o/r/issues/1/labels")] = (422, {"message": "Validation Failed", "errors": ["bad label"]})
    routes[("get", "repos/o/r/issues")] = (200, [{}] * 100)
    action = _action()

    action.apply_labels(1, "", ["bad"], "issue")
    with pytest.raises(requests.HTTPError):
        action.get("https://api.github.com/repos/o/r/missing", hard=True)
    with pytest.raises(RuntimeError, match="exceeded 10,000 items"):
        action.paginate("https://api.github.com/repos/o/r/issues")

    out = capsys.readouterr().out
    assert "Error: Validation Failed" in out and "Details: ['bad label']" in out
    assert len(calls) == 103  # 1 label POST, 1 hard GET, 101 pages


def test_discussion_labels_and_comments_use_graphql(github_api, capsys):
    """Test discussion labels resolve to repository label IDs, unknown labels apply nothing, and comments use GraphQL."""
    routes, calls = github_api
    labels = {"data": {"repository": {"labels": {"nodes": [{"name": "Bug", "id": "L1"}]}}}}
    routes[("post", "graphql")] = lambda payload: (200, labels if "labels(" in payload["query"] else {"data": {}})
    action = _action()

    action.apply_labels(2, "D2", ["bug", "missing"], "discussion")
    action.apply_labels(2, "D2", ["missing"], "discussion")
    action.add_comment(2, "D2", "Hi", "discussion")
    routes[("post", "graphql")] = (500, {})
    assert action.get_label_ids(["bug"]) == []

    variables = [payload["variables"] for _, _, payload in calls]
    assert variables[1] == {"labelableId": "D2", "labelIds": ["L1"]}
    assert variables[3] == {"discussionId": "D2", "body": "Hi"}
    out = capsys.readouterr().out
    assert "No valid labels to apply." in out and "HTTP 500" in out


@pytest.mark.parametrize(
    ("event_name", "event", "target"),
    [
        ("pull_request", {"pull_request": {"number": 3}}, "3"),
        ("issue_comment", {"comment": {"id": 9}}, "comments/9"),
        ("issues", {"issue": {"number": 4}}, "4"),
    ],
)
def test_toggle_eyes_reaction_adds_then_removes_its_reaction(github_api, event_name, event, target):
    """Test the eyes reaction lands on the PR, comment, or issue that triggered the run and is removed afterwards."""
    routes, calls = github_api
    routes[("post", f"repos/o/r/issues/{target}/reactions")] = (201, {"id": 77})
    routes[("delete", f"repos/o/r/issues/{target}/reactions/77")] = (204, {})
    action = _action(event_name=event_name, **event)

    action.toggle_eyes_reaction(True)
    action.toggle_eyes_reaction(False)
    action.toggle_eyes_reaction(False)  # already removed
    _action().toggle_eyes_reaction(True)  # nothing to react to

    assert [(m, p) for m, p, _ in calls] == [
        ("post", f"repos/o/r/issues/{target}/reactions"),
        ("delete", f"repos/o/r/issues/{target}/reactions/77"),
    ]


def test_pr_helpers_skip_bots_and_self_and_preserve_descriptions(github_api, monkeypatch):
    """Test PR author skips, live head lookup, summary replacement after an empty-body retry, and bad GraphQL data."""
    routes, calls = github_api
    monkeypatch.setattr("actions.utils.github_utils.time.sleep", lambda s: None)
    routes[("post", "graphql")] = (200, {"data": {"viewer": {"login": "bot"}}})
    assert not _action().should_skip_pr_author()
    assert _action(pull_request={"user": {"login": "bot"}}).should_skip_pr_author()
    assert _action(pull_request={"user": {"login": "renovate[bot]"}}).should_skip_pr_author()
    assert _action(pull_request={"user": {"login": "app", "type": "Bot"}}).should_skip_pr_author()
    assert not _action(pull_request={"user": {"login": "dev", "type": "User"}}).should_skip_pr_author()
    assert _action().get_pr_head_sha() is None

    new = f"## 🛠️ PR Summary\n\n{ACTIONS_CREDIT}\n\nNew"
    old = "## 🛠️ PR Summary\n\n<sub>Made with ❤️ by [Ultralytics Actions](https://github.com/ultralytics/actions)</sub>"
    intro = "## 🛠️ PR Summary\n\nThe author's own heading and text"  # never cut: it carries no App credit
    bodies = iter([{"body": None}, {"body": f"{intro}\n\n{old}\n\nOld"}, {"body": intro}])
    routes[("get", "repos/o/r/pulls/5")] = lambda _: (200, next(bodies))
    routes[("patch", "repos/o/r/pulls/5")] = (200, {})
    action = _action(pull_request={"number": 5})
    action.update_pr_description(5, new)
    assert calls[-1] == ("patch", "repos/o/r/pulls/5", {"body": f"{intro}\n\n{new}"})
    action.update_pr_description(5, new)
    assert calls[-1] == ("patch", "repos/o/r/pulls/5", {"body": f"{intro}\n\n{new}"})

    routes[("get", "repos/o/r/labels")] = (200, [{"name": "bug"}])
    assert action.get_repo_data("labels") == [{"name": "bug"}]
    routes[("post", "graphql")] = (200, {"data": {"repository": {"pullRequest": {"author": None}}}})
    assert action.get_pr_contributors() == (None, {})


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_check_versions_reject_bad_local_and_empty_remote_versions(tmp_path):
    """Test invalid local versions are never published and an empty registry version fails loudly."""
    pyproject, pubspec = tmp_path / "pyproject.toml", tmp_path / "pubspec.yaml"
    pyproject.write_text('[project]\nname = "pkg"\nversion = "1.2"\n')
    with patch("requests.get") as get:
        assert check_pypi_version(pyproject) == ("1.2", None, False)
    get.assert_not_called()

    pyproject.write_text('[project]\nname = "pkg"\nversion = "1.2.3"\n')
    pubspec.write_text("name: pkg\nversion: 1.2.3\n")
    empty = {"info": {"version": ""}, "latest": {"version": ""}}
    with patch("requests.get", return_value=MagicMock(status_code=200, **{"json.return_value": empty})):
        with pytest.raises(ValueError, match="PyPI returned an empty version"):
            check_pypi_version(pyproject)
        with pytest.raises(ValueError, match=r"pub\.dev returned an empty version"):
            check_pubdev_version(pubspec)
