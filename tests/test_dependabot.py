# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import pytest

from actions import dependabot

OLD_SHA, NEW_SHA = "a" * 40, "b" * 40
WORKFLOW = f"""jobs:
  test:
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v0.5.0
      - uses: actions/cache@{OLD_SHA} # v3.0.0
      - uses: ultralytics/actions/retry@main
      - uses: codecov/codecov-action@v5
      - uses: unknown/thing@v1
"""
ACTION = "runs:\n  steps:\n    - uses: actions/checkout@v3\n"


def test_run_groups_action_updates_into_one_pr_per_repo(github_api, monkeypatch, tmp_path):
    """Test an org scan groups major, patch, and SHA pin updates into one PR per repo, skipping branches and open PRs."""
    routes, calls = github_api
    repo = "repos/ultralytics/alpha"
    repos = [
        {"name": "alpha", "archived": False, "visibility": "public"},
        {"name": "beta", "archived": False, "visibility": "public"},  # no workflows
        {"name": "old", "archived": True, "visibility": "public"},
        {"name": "secret", "archived": False, "visibility": "private"},  # PRIVATE=false
    ]
    tree = {
        "tree": [
            {"type": "blob", "path": ".github/workflows/ci.yml"},
            {"type": "blob", "path": ".github/workflows/README.md"},
            {"type": "blob", "path": ".github/actions/runtime/action.yml"},
            {"type": "tree", "path": ".github/workflows"},
            {"type": "blob", "path": "nested/deep/action.yml"},
        ]
    }
    routes.update(
        {
            ("get", "orgs/ultralytics/repos"): (200, repos),
            ("get", f"{repo}/git/trees/HEAD"): (200, tree),
            ("get", f"{repo}/contents/.github/actions/runtime/action.yml"): (200, ACTION),
            ("get", f"{repo}/contents/.github/workflows/ci.yml"): (200, WORKFLOW),
            ("get", f"{repo}/pulls"): (
                200,
                [{"title": "Bump codecov/codecov-action from v5 to v6 in /.github/workflows"}],
            ),
            ("get", repo): (200, {"default_branch": "main"}),
            ("get", f"{repo}/git/ref/heads/main"): (200, {"object": {"sha": "base"}}),
            ("get", f"{repo}/git/commits/base"): (200, {"tree": {"sha": "tree"}}),
            ("post", f"{repo}/git/blobs"): (201, {"sha": "blob"}),
            ("post", f"{repo}/git/trees"): (201, {"sha": "tree2"}),
            ("post", f"{repo}/git/commits"): (201, {"sha": "1234567890abcdef"}),
            ("post", f"{repo}/git/refs"): (201, {}),
            ("post", f"{repo}/pulls"): (201, {"html_url": "https://github.com/ultralytics/alpha/pull/1"}),
            # Annotated release tag with a matching major tag
            ("get", "repos/actions/checkout/releases/latest"): (200, {"tag_name": "v5.0.0"}),
            ("get", "repos/actions/checkout/git/ref/tags/v5.0.0"): (200, {"object": {"type": "tag", "url": "tag"}}),
            ("get", "tag"): (200, {"object": {"sha": "c" * 40}}),
            ("get", "repos/actions/checkout/git/ref/tags/v5"): (200, {}),
            # Lightweight tags without a major tag
            ("get", "repos/astral-sh/setup-uv/releases/latest"): (200, {"tag_name": "v0.9.4"}),
            ("get", "repos/astral-sh/setup-uv/git/ref/tags/v0.9.4"): (200, {"object": {"sha": "d" * 40}}),
            ("get", "repos/actions/cache/releases/latest"): (200, {"tag_name": "v4.2.0"}),
            ("get", "repos/actions/cache/git/ref/tags/v4.2.0"): (200, {"object": {"sha": NEW_SHA}}),
            ("get", "repos/codecov/codecov-action/releases/latest"): (200, {"tag_name": "v6.0.0"}),
            ("get", "repos/codecov/codecov-action/git/ref/tags/v6"): (200, {}),
        }
    )
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setenv("PRIVATE", "false")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    dependabot.run()

    pulls = [body for method, path, body in calls if path == f"{repo}/pulls" and method == "post"]
    assert [p["title"] for p in pulls] == ["Bump GitHub Actions in /.github/workflows"]
    assert pulls[0]["head"] == "dependabot/github_actions/bump-github-actions-in-github-workflows-12345678"
    assert all(
        line in pulls[0]["body"]
        for line in (
            "- `actions/cache`: v3.0.0 -> v4.2.0",
            "- `actions/checkout`: various versions -> v5",
            "- `astral-sh/setup-uv`: v0.5.0 -> v0.9.4",
        )
    )
    blobs = {body["content"] for _, path, body in calls if path.endswith("/git/blobs")}
    assert blobs == {
        ACTION.replace("@v3", "@v5"),
        WORKFLOW.replace("checkout@v4", "checkout@v5")
        .replace("setup-uv@v0.5.0", "setup-uv@v0.9.4")
        .replace(f"{OLD_SHA} # v3.0.0", f"{NEW_SHA} # v4.2.0"),
    }
    assert not any("/old/" in path or "/secret/" in path for _, path, _ in calls)
    assert "**Repos scanned:** 2 | **PRs created:** 1 | **Skipped:** 1" in summary.read_text()


def test_run_single_action_and_open_pr_skips(github_api, monkeypatch):
    """Test single-action PR title/branch compatibility, open grouped/individual skips, and PR creation failure."""
    routes, calls = github_api
    repos = [
        {"name": "single", "archived": False, "visibility": "public"},
        {"name": "already-grouped", "archived": False, "visibility": "public"},
        {"name": "all-open", "archived": False, "visibility": "public"},
        {"name": "failing", "archived": False, "visibility": "public"},
    ]
    tree = {"tree": [{"type": "blob", "path": ".github/workflows/ci.yml"}]}
    routes.update(
        {
            ("get", "orgs/ultralytics/repos"): (200, repos),
            ("get", "repos/actions/checkout/releases/latest"): (200, {"tag_name": "v5.0.0"}),
            ("get", "repos/actions/checkout/git/ref/tags/v5.0.0"): (200, {"object": {"sha": "c" * 40}}),
            ("get", "repos/actions/checkout/git/ref/tags/v5"): (200, {}),
        }
    )
    for name in ("single", "already-grouped", "all-open", "failing"):
        r = f"repos/ultralytics/{name}"
        routes.update(
            {
                ("get", f"{r}/git/trees/HEAD"): (200, tree),
                ("get", f"{r}/contents/.github/workflows/ci.yml"): (200, "steps:\n  - uses: actions/checkout@v4\n"),
                ("get", r): (200, {"default_branch": "main"}),
                ("get", f"{r}/git/ref/heads/main"): (200, {"object": {"sha": "base"}}),
                ("get", f"{r}/git/commits/base"): (200, {"tree": {"sha": "tree"}}),
                ("post", f"{r}/git/blobs"): (201, {"sha": "blob"}),
                ("post", f"{r}/git/trees"): (201, {"sha": "tree2"}),
                ("post", f"{r}/git/commits"): (201, {"sha": "abcdef1234567890"}),
                ("post", f"{r}/git/refs"): (201, {}),
                ("post", f"{r}/pulls"): (201, {"html_url": f"https://github.com/ultralytics/{name}/pull/1"}),
            }
        )
    routes[("get", "repos/ultralytics/single/pulls")] = (200, [])
    routes[("get", "repos/ultralytics/already-grouped/pulls")] = (200, [{"title": dependabot.GROUPED_PR_TITLE}])
    routes[("get", "repos/ultralytics/all-open/pulls")] = (
        200,
        [{"title": "Bump actions/checkout from v4 to v5 in /.github/workflows"}],
    )
    routes[("get", "repos/ultralytics/failing/pulls")] = (200, [])
    routes[("post", "repos/ultralytics/failing/pulls")] = (422, {"message": "Validation Failed"})
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    with pytest.raises(RuntimeError, match="ultralytics/failing: failed to create PR"):
        dependabot.run()

    single_pulls = [b for m, p, b in calls if p == "repos/ultralytics/single/pulls" and m == "post"]
    assert [p["title"] for p in single_pulls] == ["Bump actions/checkout from v4 to v5 in /.github/workflows"]
    assert (
        single_pulls[0]["head"]
        == "dependabot/github_actions/bump-actions-checkout-from-v4-to-v5-in-github-workf-abcdef12"
    )
    assert not any(
        p in {"repos/ultralytics/already-grouped/pulls", "repos/ultralytics/all-open/pulls"} and m == "post"
        for m, p, _ in calls
    )
