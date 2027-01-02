# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import subprocess
from unittest.mock import MagicMock

import pytest
import requests


@pytest.fixture
def github_api(monkeypatch):
    """Serve `(method, path)` routes from a fake GitHub API, recording every request; unlisted routes return 404.

    A route maps to `(status, data)`, where str data is the response text, or to a callable taking the JSON payload.
    """
    routes, calls = {}, []

    def handler(method):
        """Build a requests.Session method that answers from routes."""

        def request(url, headers=None, json=None, **kwargs):
            """Record the request and return its canned response."""
            path = url.replace("https://api.github.com/", "")
            calls.append((method, path, json))
            route = routes.get((method, path), (404, {"message": "Not Found"}))
            diff = path.replace("?per_page=1&page=2", "")
            if diff != path and (method, diff) in routes:  # a diff's start: name the route that the fake Git reads
                route = (routes[method, diff][0], {"merge_base_commit": {"sha": diff}, "ahead_by": 1})
            status, data = route(json) if callable(route) else route
            return MagicMock(
                status_code=status,
                text=data if isinstance(data, str) else data.get("diff", "") if isinstance(data, dict) else "",
                **{
                    "json.return_value": {} if isinstance(data, str) else data,
                    "elapsed.total_seconds.return_value": 0.1,
                    "raise_for_status.side_effect": requests.HTTPError(status) if status >= 400 else None,
                },
            )

        return request

    for method in ("get", "post", "patch", "put", "delete"):
        monkeypatch.setattr(f"requests.Session.{method}", MagicMock(side_effect=handler(method)))

    def git(self, *args, stdin=""):
        """Serve a diff from its compare route, and files from their contents and trees routes."""
        if args[0] == "cat-file":
            sha, _, path = stdin.strip().partition(":")
            status, text = routes.get(("get", f"repos/{self.repository}/contents/{path}?ref={sha}"), (404, ""))
            return f"{sha} blob {len(text)}\n{text}\n" if status == 200 else f"{stdin.strip()} missing\n"
        if args[0] == "ls-tree":
            tree = routes["get", f"repos/{self.repository}/git/trees/{args[-1]}?recursive=1"][1]["tree"]
            return "".join(f"100644 blob {'a' * 40} 1\t{entry['path']}\0" for entry in tree)
        if "grep" in args:
            raise subprocess.CalledProcessError(1, "git grep")  # no match
        if args[0] != "diff":
            return ""
        data = routes["get", args[1]][1]
        return data.get("diff", "") if isinstance(data, dict) else data

    monkeypatch.setattr("actions.utils.github_utils.time.sleep", lambda seconds: None)
    monkeypatch.setattr("actions.utils.github_utils.Action.git", git)
    return routes, calls
