# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import json
import sys
from unittest.mock import MagicMock, patch

import pytest

from actions import __version__
from actions.utils import Action, check_pubdev_version, check_pypi_version, ultralytics_actions_info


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
    """Test PR contributor credit excludes bot commit users, which GitHub types as User."""
    action = Action(
        token="test-token",
        event_data={"repository": {"full_name": "test/repo"}, "pull_request": {"number": 123}},
    )
    data = {
        "author": {"login": "pr-author", "__typename": "User"},
        "reviews": {"nodes": []},
        "comments": {"nodes": []},
        "commits": {
            "totalCount": 1,
            "nodes": [
                {
                    "commit": {
                        "author": {"user": {"login": "github-actions[bot]"}},
                        "committer": {"user": {"login": "teammate"}},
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
