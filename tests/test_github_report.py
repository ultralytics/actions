# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import json
import urllib.error
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from actions import failed_scheduled_actions, github_report


def test_paginate_only_skips_http_errors_when_allowed(monkeypatch):
    """Org-level auth failures should raise, while allowed per-repo misses can be skipped."""

    def fake_get(path, params=None, token=None, allow_skip=False):
        if allow_skip:
            return
        raise PermissionError(path)

    monkeypatch.setattr(failed_scheduled_actions, "github_get", fake_get)

    assert failed_scheduled_actions.paginate("/repos/ultralytics/repo/actions/runs", allow_skip=True) == []

    try:
        failed_scheduled_actions.paginate("/orgs/ultralytics/repos")
    except PermissionError as e:
        assert str(e) == "/orgs/ultralytics/repos"
    else:
        raise AssertionError("Expected org listing failure to raise")


def test_failed_scheduled_actions_visibility_guards(capsys):
    """Invalid and unsafe visibility inputs fall back to public repositories."""
    assert failed_scheduled_actions.parse_visibility("public,invalid", "private") == ["public"]
    assert failed_scheduled_actions.parse_visibility("invalid", "private") == ["public"]
    assert failed_scheduled_actions.parse_visibility("private", "public") == ["public"]

    output = capsys.readouterr().out
    assert "Invalid visibility values: invalid" in output
    assert "No valid visibility values" in output
    assert "Restricting to public only" in output


def test_github_get_requires_token(monkeypatch):
    """GitHub API calls require an auth token."""
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    try:
        failed_scheduled_actions.github_get("/user")
    except RuntimeError as e:
        assert str(e) == "GH_TOKEN or GITHUB_TOKEN is required"
    else:
        raise AssertionError("Expected missing token to raise")


def test_github_get_fetches_json(monkeypatch):
    """GitHub API responses are decoded from the requested URL."""
    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self):
            return b'{"ok": true}'

    def fake_urlopen(request, timeout):
        requests.append((request.full_url, timeout, request.headers["Authorization"]))
        if len(requests) == 1:
            raise urllib.error.HTTPError("url", 504, "Gateway Timeout", {}, None)
        return Response()

    monkeypatch.setenv("GH_TOKEN", "token")
    monkeypatch.setattr(failed_scheduled_actions.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(failed_scheduled_actions.time, "sleep", lambda _: None)

    assert failed_scheduled_actions.github_get("/repos/ultralytics/actions", {"page": 1}) == {"ok": True}
    assert requests == [("https://api.github.com/repos/ultralytics/actions?page=1", 60, "Bearer token")] * 2


def test_github_get_skips_allowed_repo_errors(monkeypatch, capsys):
    """Allowed per-repo 403/404 API misses are skipped unless they are rate limits."""

    class Body:
        def __init__(self, text):
            self.text = text

        def read(self):
            return self.text

        def close(self):
            pass

    monkeypatch.setenv("GH_TOKEN", "token")
    monkeypatch.setattr(
        failed_scheduled_actions.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            urllib.error.HTTPError("url", 404, "Not Found", {"X-RateLimit-Remaining": "1"}, Body(b"missing"))
        ),
    )

    assert failed_scheduled_actions.github_get("/repos/missing/actions/runs", allow_skip=True) is None
    assert "Skipping /repos/missing/actions/runs: 404" in capsys.readouterr().out

    monkeypatch.setattr(
        failed_scheduled_actions.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            urllib.error.HTTPError("url", 403, "Forbidden", {"X-RateLimit-Remaining": "0"}, Body(b"rate limit"))
        ),
    )
    try:
        failed_scheduled_actions.github_get("/orgs/ultralytics/repos", allow_skip=True)
    except urllib.error.HTTPError as e:
        assert e.code == 403
    else:
        raise AssertionError("Expected rate limit to raise")


def test_paginate_collects_until_short_page(monkeypatch):
    """Pagination stops after the first short page and sleeps between full pages."""
    pages = [
        [{"id": i} for i in range(100)],
        [{"id": 100}],
    ]
    sleeps = []

    def fake_get(path, params=None, token=None, allow_skip=False):
        assert path == "/items"
        return pages[params["page"] - 1]

    monkeypatch.setattr(failed_scheduled_actions, "github_get", fake_get)
    monkeypatch.setattr(failed_scheduled_actions.time, "sleep", lambda seconds: sleeps.append(seconds))

    assert len(failed_scheduled_actions.paginate("/items")) == 101
    assert sleeps == [0.2]


def fake_runs_api(monkeypatch, failed, later=()):
    """Serve one repository's failed runs by status and window, and each workflow's runs by trigger, status and time."""

    def fake_paginate(path, params=None, **kwargs):
        if path == "/orgs/ultralytics/repos":
            return [{"full_name": "ultralytics/repo", "default_branch": "main", "visibility": "public"}]
        assert path == "/repos/ultralytics/repo/actions/runs" and params["branch"] == "main"
        since = params.get("created", ">=")[2:]
        return [run for run in failed if run["conclusion"] == params["status"] and run["created_at"] >= since]

    def fake_get(path, params=None, **kwargs):
        assert params["status"] == "success" and params["per_page"] == 10 and params["branch"] == "main"
        workflow_id, since = int(path.split("/")[-2]), params["created"][1:]
        return {
            "workflow_runs": [
                r
                for r in later
                if (r["workflow_id"], r["event"], r["conclusion"]) == (workflow_id, params["event"], "success")
                and r["created_at"] > since
            ][:10]
        }

    monkeypatch.setattr(failed_scheduled_actions, "paginate", fake_paginate)
    monkeypatch.setattr(failed_scheduled_actions, "github_get", fake_get)


def test_collect_failed_actions_newest_run_per_workflow_and_trigger(monkeypatch):
    """A failure is reported unless a later run of the same workflow and trigger passed; a fork's PR run never is."""
    now = datetime.now(timezone.utc)
    run = {"created_at": f"{now - timedelta(hours=2):%Y-%m-%dT%H:%M:%SZ}", "conclusion": "failure"}
    run["head_repository"] = {"full_name": "ultralytics/repo"}
    later = f"{now - timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"
    nightly = {**run, "workflow_id": 1, "name": "Nightly", "event": "schedule"}
    links = {**run, "workflow_id": 2, "name": "Links", "event": "push", "conclusion": "timed_out"}
    links["head_sha"] = "abcdef123456"
    ci = {**run, "workflow_id": 3, "name": "CI", "event": "schedule"}
    fork_pr = {**ci, "event": "pull_request", "head_repository": {"full_name": "fork/repo"}}
    # Nightly passed since; CI passed only on push and was skipped on schedule since, so it still fails on schedule
    fake_runs_api(
        monkeypatch,
        [nightly, links, ci, fork_pr],
        [
            {**nightly, "created_at": later, "conclusion": "success"},
            {**ci, "created_at": later, "conclusion": "skipped"},
            {**ci, "created_at": later, "event": "push", "conclusion": "success"},
        ],
    )

    failures = failed_scheduled_actions.collect_failed_actions(
        visibility="all", repo_visibility="private", token="token"
    )

    assert [(f["workflow"], f["event"], f["sha"]) for f in failures] == [
        ("CI", "schedule", ""),
        ("Links", "push", "abcdef1"),
    ]


def test_collect_failed_actions_respects_days_window(monkeypatch):
    """Failed runs older than the requested window should be omitted."""
    old = {"workflow_id": 1, "name": "Nightly", "event": "schedule", "conclusion": "failure"}
    old["head_repository"] = {"full_name": "ultralytics/repo"}
    old["created_at"] = f"{datetime.now(timezone.utc) - timedelta(days=2):%Y-%m-%dT%H:%M:%SZ}"
    fake_runs_api(monkeypatch, [old])

    assert failed_scheduled_actions.collect_failed_actions(days=1, token="token") == []
    assert failed_scheduled_actions.collect_failed_actions(days=3, token="token")


def test_format_report_links_failures():
    """Report output includes concise failure details and backlinks."""
    report = failed_scheduled_actions.format_report(
        [
            {
                "repo": "ultralytics/private-repo",
                "repo_url": "https://github.com/ultralytics/private-repo",
                "visibility": "private",
                "workflow": "Nightly",
                "event": "push",
                "branch": "main",
                "run_number": 7,
                "failed_at": "2026-06-30T01:02:03Z",
                "sha": "abcdef1",
                "title": "Nightly",
                "url": "https://github.com/ultralytics/private-repo/actions/runs/7",
            }
        ]
    )

    assert "# Failed Default Branch Actions" in report
    assert "**1 failing default-branch workflow run** across **1 repository**." in report
    assert "**By Event:** `push` 1" in report
    assert "## 📦 [private-repo](https://github.com/ultralytics/private-repo)" in report
    assert "failed run" not in report
    assert "(private)" not in report
    assert "**Nightly** (`push`) on `main` failed at 2026-06-30 01:02:03 UTC" in report
    assert "[Run #7](https://github.com/ultralytics/private-repo/actions/runs/7)" in report


def test_format_pr_report_lists_open_prs(monkeypatch):
    """The PR report includes age phases and short linked repository headings."""
    monkeypatch.setattr(github_report, "get_age_days", lambda created_at: 8)
    report = github_report.format_pr_report(
        [
            {
                "repository": {"name": "private-repo"},
                "number": 9,
                "title": "Bump actions/cache in /.github/workflows/ci.yml",
                "url": "https://github.com/ultralytics/private-repo/pull/9",
                "createdAt": "2026-06-30T01:02:03Z",
            }
        ],
        {"private-repo": "https://github.com/ultralytics/private-repo"},
        "all",
    )

    assert "# 🔍 Open Pull Requests - Ultralytics Organization" in report
    assert "**Total:** 1 open PRs across 1/1 all repos" in report
    assert "**By Phase:** 🆕 0 New | 🟢 0 ≤7d | 🟡 1 ≤30d | 🔴 0 >30d" in report
    assert "## 📦 [private-repo](https://github.com/ultralytics/private-repo) - 1 open PR" in report
    assert "[#9](https://github.com/ultralytics/private-repo/pull/9)" in report


def test_collect_repos_filters_single_visibility(monkeypatch):
    """A single visibility input should not include other accessible repository types."""
    monkeypatch.setattr(
        github_report,
        "gh_json",
        lambda args: [
            {
                "name": "public-repo",
                "url": "https://github.com/ultralytics/public-repo",
                "visibility": "public",
                "isArchived": False,
            },
            {
                "name": "private-repo",
                "url": "https://github.com/ultralytics/private-repo",
                "visibility": "private",
                "isArchived": False,
            },
            {
                "name": "archived-repo",
                "url": "https://github.com/ultralytics/archived-repo",
                "visibility": "public",
                "isArchived": True,
            },
        ],
    )

    repos, visibility = github_report.collect_repos("ultralytics", "public", "public")

    assert visibility == "public"
    assert repos == {"public-repo": "https://github.com/ultralytics/public-repo"}


def test_github_report_runs_enabled_sections(monkeypatch):
    """The shared report driver runs PR and failed Actions sections by default."""
    calls = []
    monkeypatch.setattr(github_report, "run_pr_report", lambda: calls.append("prs"))
    monkeypatch.setattr(github_report.failed_scheduled_actions, "run", lambda: calls.append("actions"))

    github_report.run()

    assert calls == ["prs", "actions"]


def test_github_report_keeps_failed_scheduled_actions_alias(monkeypatch):
    """The old failed_scheduled_actions input remains a compatibility alias."""
    calls = []
    monkeypatch.setenv("REPORT_PRS", "false")
    monkeypatch.setenv("REPORT_FAILED_SCHEDULED_ACTIONS", "false")
    monkeypatch.setattr(github_report, "run_pr_report", lambda: calls.append("prs"))
    monkeypatch.setattr(github_report.failed_scheduled_actions, "run", lambda: calls.append("actions"))

    github_report.run()

    assert calls == []


def test_auto_merge_actions_prs_merges_eligible_update(monkeypatch):
    """Eligible GitHub Actions update PRs are merged when checks pass."""
    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        if cmd[:4] == ["gh", "pr", "list", "--repo"]:
            if "app/dependabot" not in cmd:
                return type("Result", (), {"returncode": 0, "stdout": "[]", "stderr": ""})
            return type(
                "Result",
                (),
                {
                    "returncode": 0,
                    "stdout": (
                        '[{"number": 9, "title": "Bump actions/cache in /.github/workflows/ci.yml", '
                        '"url": "https://github.com/ultralytics/repo/pull/9", '
                        '"files": [{"path": ".github/workflows/ci.yml"}], '
                        '"headRefName": "dependabot/x", "headRefOid": "abc123", "mergeable": "MERGEABLE", '
                        '"statusCheckRollup": [{"name": "CI", "conclusion": "SUCCESS"}]}]'
                    ),
                    "stderr": "",
                },
            )
        if cmd[:2] == ["gh", "api"] and "/actions/runs" in cmd[2]:
            runs = {"total_count": 1, "workflow_runs": [{"name": "CI", "status": "completed", "conclusion": "success"}]}
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(runs), "stderr": ""})
        if cmd[:3] == ["gh", "pr", "merge"]:
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})
        raise AssertionError(cmd)

    monkeypatch.setattr(github_report.subprocess, "run", fake_run)
    monkeypatch.setattr(github_report, "dependabot_pr_state", lambda *args: (True, False))

    report = github_report.auto_merge_actions_prs("ultralytics", {"repo": "https://github.com/ultralytics/repo"})

    assert "- ✅ Merged ultralytics/repo#9" in report
    assert "**Summary:** Found 1 | Merged 1 | Skipped 0" in report
    merge = next(command for command in commands if command[:3] == ["gh", "pr", "merge"])
    assert merge[-2:] == ["--match-head-commit", "abc123"]


def test_auto_merge_actions_prs_merges_labeled_dependabot_update(monkeypatch):
    """Dependabot PRs merge when checks pass and Dependabot itself applied the automerge label and wrote every commit."""
    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        if cmd[:4] == ["gh", "pr", "list", "--repo"]:
            if "app/dependabot" not in cmd:
                return type("Result", (), {"returncode": 0, "stdout": "[]", "stderr": ""})
            return type(
                "Result",
                (),
                {
                    "returncode": 0,
                    "stdout": (
                        '[{"number": 9, "title": "Bump the gradle group across 2 directories with 3 updates", '
                        '"url": "https://github.com/ultralytics/repo/pull/9", '
                        '"files": [{"path": "android/build.gradle"}], '
                        '"labels": [{"name": "dependencies"}, {"name": "automerge"}], '
                        '"headRefName": "dependabot/x", "headRefOid": "abc123", "mergeable": "MERGEABLE", '
                        '"statusCheckRollup": [{"name": "tests", "workflowName": "CI", "conclusion": "SUCCESS"}]}, '
                        '{"number": 10, "title": "Bump the pub group with 2 updates", '
                        '"url": "https://github.com/ultralytics/repo/pull/10", '
                        '"files": [{"path": "pubspec.yaml"}], '
                        '"labels": [{"name": "dependencies"}], '
                        '"mergeable": "MERGEABLE", '
                        '"statusCheckRollup": [{"name": "CI", "conclusion": "SUCCESS"}]}]'
                    ),
                    "stderr": "",
                },
            )
        if cmd[:2] == ["gh", "api"]:
            if "/actions/runs" in cmd[2]:
                stdout = json.dumps({"total_count": len(runs), "workflow_runs": runs})
            else:
                stdout = json.dumps(events if "/events" in cmd[2] else pushes)
            return type("Result", (), {"returncode": 0, "stdout": stdout, "stderr": ""})
        if cmd[:3] == ["gh", "pr", "merge"]:
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})
        raise AssertionError(cmd)

    monkeypatch.setattr(github_report.subprocess, "run", fake_run)

    runs = [{"name": "CI", "status": "completed", "conclusion": "success"}]
    pushes = [{"activity_type": "branch_creation", "after": "abc123", "actor": {"login": "dependabot[bot]"}}]
    for actor in ("triager", "dependabot[bot]"):  # a label a person added does not opt a PR in
        events = [{"event": "labeled", "label": {"name": "automerge"}, "actor": {"login": actor}}]
        report = github_report.auto_merge_actions_prs("ultralytics", {"repo": "https://github.com/ultralytics/repo"})
        assert any(command[:3] == ["gh", "pr", "merge"] for command in commands) == (actor == "dependabot[bot]")
    assert "- ✅ Merged ultralytics/repo#9" in report
    assert "#10" not in report
    assert "**Summary:** Found 1 | Merged 1 | Skipped 0" in report
    assert [command[3] for command in commands if command[:3] == ["gh", "pr", "merge"]] == ["9"]

    def state(head="abc123"):
        return github_report.dependabot_pr_state("ultralytics", "repo", 9, "dependabot/x", head)

    assert state() == (True, True)
    removed = {"event": "unlabeled", "label": {"name": "automerge"}, "actor": {"login": "maintainer"}}
    events += [removed, {**events[0], "actor": {"login": "triager"}}]
    assert state() == (True, False)  # re-adding a removed label does not opt a PR in
    events = [events[0], {"event": "base_ref_changed", "actor": {"login": "maintainer"}}]
    assert state() == (False, True)  # nor does pointing it at another branch make it mergeable
    events = events[:1]
    assert not state("def456")[0]  # a head pushed after the check
    pushes = [{"activity_type": "force_push", "after": "abc123", "actor": {"login": "maintainer"}}]
    assert not state()[0]  # a head someone other than Dependabot pushed, whoever authored its commits
    pushes = None  # what gh_json returns when the API call fails
    assert not state()[0]
    pushes = [{"activity_type": "branch_creation", "after": "abc123", "actor": {"login": "dependabot[bot]"}}]
    events = None  # a failed events call must not read as a history with no base change
    assert state() == (False, False)
    runs = [{"name": "CI", "status": "in_progress", "conclusion": None}]  # jobs still to come may not have checks yet
    assert not github_report.ci_passed("ultralytics", "repo", "abc123")
    runs = [{"name": "CI", "status": "completed", "conclusion": c} for c in ("success", "cancelled")]  # newest first
    assert github_report.ci_passed("ultralytics", "repo", "abc123")


def test_auto_merge_actions_prs_skips_without_passing_checks(monkeypatch):
    """Empty, pending, skipped, or neutral status checks should not be auto-merged."""
    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        if cmd[:4] == ["gh", "pr", "list", "--repo"]:
            if "app/dependabot" not in cmd:
                return type("Result", (), {"returncode": 0, "stdout": "[]", "stderr": ""})
            return type(
                "Result",
                (),
                {
                    "returncode": 0,
                    "stdout": (
                        '[{"number": 9, "title": "Bump actions/cache in /.github/workflows/ci.yml", '
                        '"url": "https://github.com/ultralytics/repo/pull/9", '
                        '"files": [{"path": ".github/workflows/ci.yml"}], '
                        '"headRefName": "dependabot/x", "headRefOid": "abc123", "mergeable": "MERGEABLE", "statusCheckRollup": []}, '
                        '{"number": 10, "title": "Bump actions/cache in /.github/workflows/ci.yml", '
                        '"url": "https://github.com/ultralytics/repo/pull/10", '
                        '"files": [{"path": ".github/workflows/ci.yml"}], '
                        '"headRefName": "dependabot/x", "headRefOid": "abc123", "mergeable": "MERGEABLE", '
                        '"statusCheckRollup": [{"name": "CI", "conclusion": null, "state": "PENDING"}]}, '
                        '{"number": 11, "title": "Bump actions/cache in /.github/workflows/ci.yml", '
                        '"url": "https://github.com/ultralytics/repo/pull/11", '
                        '"files": [{"path": ".github/workflows/ci.yml"}], '
                        '"headRefName": "dependabot/x", "headRefOid": "abc123", "mergeable": "MERGEABLE", '
                        '"statusCheckRollup": [{"name": "CI", "conclusion": "SKIPPED"}]}, '
                        '{"number": 12, "title": "Bump actions/cache in /.github/workflows/ci.yml", '
                        '"url": "https://github.com/ultralytics/repo/pull/12", '
                        '"files": [{"path": ".github/workflows/ci.yml"}], '
                        '"headRefName": "dependabot/x", "headRefOid": "abc123", "mergeable": "MERGEABLE", '
                        '"statusCheckRollup": [{"name": "CI", "conclusion": "NEUTRAL"}]}]'
                    ),
                    "stderr": "",
                },
            )
        if cmd[:2] == ["gh", "api"] and "/actions/runs" in cmd[2]:
            runs = {"total_count": 1, "workflow_runs": [{"name": "CI", "status": "completed", "conclusion": "success"}]}
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(runs), "stderr": ""})
        if cmd[:3] == ["gh", "pr", "merge"]:
            raise AssertionError("Unexpected merge")
        raise AssertionError(cmd)

    monkeypatch.setattr(github_report.subprocess, "run", fake_run)
    monkeypatch.setattr(github_report, "dependabot_pr_state", lambda *args: (True, False))

    report = github_report.auto_merge_actions_prs("ultralytics", {"repo": "https://github.com/ultralytics/repo"})

    assert "- ❌ ultralytics/repo#9: no status checks found" in report
    assert "- ❌ ultralytics/repo#10: checks not passing (CI)" in report
    assert "- ❌ ultralytics/repo#11: checks not passing (CI)" in report
    assert "- ❌ ultralytics/repo#12: checks not passing (CI)" in report
    assert "**Summary:** Found 4 | Merged 0 | Skipped 4" in report
    assert not any(command[:3] == ["gh", "pr", "merge"] for command in commands)


def test_auto_merge_actions_prs_skips_mixed_files(monkeypatch):
    """GitHub Actions update PRs with unrelated files should not be auto-merged."""
    commands = []

    def fake_run(cmd, capture_output=True, text=True, check=False):
        commands.append(cmd)
        if cmd[:4] == ["gh", "pr", "list", "--repo"]:
            if "app/dependabot" not in cmd:
                return type("Result", (), {"returncode": 0, "stdout": "[]", "stderr": ""})
            return type(
                "Result",
                (),
                {
                    "returncode": 0,
                    "stdout": (
                        '[{"number": 9, "title": "Bump actions/cache in /.github/workflows/ci.yml", '
                        '"url": "https://github.com/ultralytics/repo/pull/9", '
                        '"files": [{"path": ".github/workflows/ci.yml"}, {"path": "actions/github_report.py"}], '
                        '"headRefName": "dependabot/x", "headRefOid": "abc123", "mergeable": "MERGEABLE", '
                        '"statusCheckRollup": [{"name": "CI", "conclusion": "SUCCESS"}]}]'
                    ),
                    "stderr": "",
                },
            )
        if cmd[:3] == ["gh", "pr", "merge"]:
            raise AssertionError("Unexpected merge")
        raise AssertionError(cmd)

    monkeypatch.setattr(github_report.subprocess, "run", fake_run)
    monkeypatch.setattr(github_report, "dependabot_pr_state", lambda *args: (True, False))

    report = github_report.auto_merge_actions_prs("ultralytics", {"repo": "https://github.com/ultralytics/repo"})

    assert "- ❌ ultralytics/repo#9: mixed or non-action files" in report
    assert "**Summary:** Found 1 | Merged 0 | Skipped 1" in report
    assert not any(command[:3] == ["gh", "pr", "merge"] for command in commands)


def test_failed_scheduled_actions_summary_appends_section_break(tmp_path, monkeypatch):
    """Appending after existing summary content should not concatenate Markdown headings."""
    summary = tmp_path / "summary.md"
    summary.write_text("**Summary:** Found 0 | Merged 0 | Skipped 0\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(failed_scheduled_actions, "collect_failed_actions", lambda *args, **kwargs: [])

    failed_scheduled_actions.run()

    assert "Skipped 0\n\n# Failed Default Branch Actions" in summary.read_text()


def test_github_report_helpers_and_open_prs(monkeypatch):
    """Status check shapes, age phases, and open PR filtering are handled for each input form."""
    assert github_report.get_status_checks({"contexts": [{"state": "SUCCESS"}]}) == [{"state": "SUCCESS"}]
    assert github_report.get_status_checks(None) == []
    assert [github_report.get_phase_emoji(days)[0] for days in (0, 7, 30, 31)] == ["🆕", "🟢", "🟡", "🔴"]
    assert github_report.get_age_days(datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")) == 0
    stdout = '[{"repository": {"name": "repo"}}, {"repository": {"name": "other"}}]'
    monkeypatch.setattr(
        github_report.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=stdout, returncode=0)
    )
    assert github_report.collect_open_prs("ultralytics", {"repo": "url"}) == [{"repository": {"name": "repo"}}]


def test_format_pr_report_empty_and_truncated(monkeypatch):
    """The PR report handles no PRs and truncates long per-repo lists."""
    assert "No open PRs found" in github_report.format_pr_report([], {}, "public")
    monkeypatch.setattr(github_report, "get_age_days", lambda created_at: 0)
    prs = [{"repository": {"name": "repo"}, "number": i, "title": "t", "url": "u", "createdAt": ""} for i in range(31)]
    assert "- ... 1 more PRs" in github_report.format_pr_report(prs, {"repo": "url"}, "public")


def test_run_pr_report_writes_step_summary(tmp_path, monkeypatch):
    """The PR report is appended to the step summary with auto-merge enabled or disabled."""
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("AUTO_MERGE_ACTIONS_PRS", "false")
    monkeypatch.setattr(github_report, "collect_repos", lambda *args: ({}, "public"))
    github_report.run_pr_report()
    assert "Auto-merge disabled" in summary.read_text()

    monkeypatch.setenv("AUTO_MERGE_ACTIONS_PRS", "true")
    monkeypatch.setattr(github_report, "collect_repos", lambda *args: ({"repo": "url"}, "public"))
    monkeypatch.setattr(github_report, "collect_open_prs", lambda *args: [])
    monkeypatch.setattr(github_report, "auto_merge_actions_prs", lambda *args: "merged\n")
    github_report.run_pr_report()
    assert summary.read_text().endswith("merged\n")


def test_auto_merge_actions_prs_conflicts_failures_and_repo_limit(monkeypatch):
    """Conflicting, failed, unrelated, and second-per-repo PRs are skipped while one eligible PR merges."""

    def pr(number, mergeable, title="Bump actions/cache in /.github/workflows/ci.yml"):
        rollup = {"contexts": [{"context": "CI", "state": "SUCCESS"}]}
        return {
            "number": number,
            "title": title,
            "files": [{"path": "action.yml"}],
            "headRefName": f"dependabot/{number}",
            "headRefOid": f"sha{number}",
            "mergeable": mergeable,
            "statusCheckRollup": rollup,
        }

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["gh", "pr", "list"]:
            if "app/dependabot" not in cmd:
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            prs = [
                pr(1, "CONFLICTING"),
                pr(2, "MERGEABLE"),
                pr(3, "MERGEABLE"),
                pr(4, "MERGEABLE"),
                pr(5, "MERGEABLE", "Other"),
            ]
            return SimpleNamespace(returncode=0, stdout=json.dumps(prs), stderr="")
        if cmd[:2] == ["gh", "api"] and "/actions/runs" in cmd[2]:
            runs = {"total_count": 1, "workflow_runs": [{"name": "CI", "status": "completed", "conclusion": "success"}]}
            return SimpleNamespace(returncode=0, stdout=json.dumps(runs), stderr="")
        return SimpleNamespace(returncode=int(cmd[3] == "2"), stdout="", stderr="boom")

    monkeypatch.setattr(github_report.subprocess, "run", fake_run)
    monkeypatch.setattr(github_report, "dependabot_pr_state", lambda *args: (True, False))
    report = github_report.auto_merge_actions_prs("ultralytics", {"repo": "url"})

    assert "- ❌ ultralytics/repo#1: merge conflicts" in report
    assert "- ❌ ultralytics/repo#2: boom" in report
    assert "- ✅ Merged ultralytics/repo#3" in report
    assert "**Summary:** Found 4 | Merged 1 | Skipped 3" in report
