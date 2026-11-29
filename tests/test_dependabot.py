# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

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


def test_run_opens_one_pr_per_action_update(github_api, monkeypatch, tmp_path):
    """Test an org scan updates major, patch, and SHA pins in one PR per action, skipping branches and open PRs."""
    routes, calls = github_api
    repo = "repos/ultralytics/alpha"
    repos = [
        {"name": "alpha", "archived": False, "visibility": "public"},
        {"name": "beta", "archived": False, "visibility": "public"},  # no workflows
        {"name": "old", "archived": True, "visibility": "public"},
        {"name": "secret", "archived": False, "visibility": "private"},  # PRIVATE=false
    ]
    workflows = [{"name": "ci.yml", "path": ".github/workflows/ci.yml"}, {"name": "README.md", "path": "README.md"}]
    routes.update(
        {
            ("get", "orgs/ultralytics/repos"): (200, repos),
            ("get", f"{repo}/contents/.github/workflows"): (200, workflows),
            ("get", f"{repo}/contents/action.yml"): (200, ACTION),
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
            ("post", f"{repo}/git/commits"): (201, {"sha": "commit"}),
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

    assert [body["title"] for method, path, body in calls if path == f"{repo}/pulls" and method == "post"] == [
        "Bump actions/checkout from various versions to v5 in /.github/workflows",
        "Bump astral-sh/setup-uv from v0.5.0 to v0.9.4 in /.github/workflows",
        "Bump actions/cache from v3.0.0 to v4.2.0 in /.github/workflows",
    ]
    blobs = [body["content"] for _, path, body in calls if path.endswith("/git/blobs")]
    assert set(blobs[:2]) == {ACTION.replace("@v3", "@v5"), WORKFLOW.replace("checkout@v4", "checkout@v5")}
    assert blobs[2] == WORKFLOW.replace("setup-uv@v0.5.0", "setup-uv@v0.9.4")
    assert blobs[3] == WORKFLOW.replace(f"{OLD_SHA} # v3.0.0", f"{NEW_SHA} # v4.2.0")
    assert not any("/old/" in path or "/secret/" in path for _, path, _ in calls)
    assert "**Repos scanned:** 2 | **PRs created:** 3 | **Skipped:** 1" in summary.read_text()

