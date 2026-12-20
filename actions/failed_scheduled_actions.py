# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license
"""Report failed GitHub Actions on default branches across an organization."""

from __future__ import annotations

import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

FAILED_CONCLUSIONS = {"failure", "timed_out", "action_required", "startup_failure", "cancelled"}
VALID_VISIBILITIES = {"public", "private", "internal", "all"}


def resolve_repo_visibility(visibility_input, repo_visibility=None, token=None):
    """Return lowercased repository visibility, querying GitHub when omitted for non-public scans."""
    if repo_visibility := (repo_visibility or "").lower():
        return repo_visibility
    requested = {v.strip().lower() for v in visibility_input.split(",") if v.strip()} & VALID_VISIBILITIES
    if not requested or requested == {"public"}:
        return ""
    if not (repo := os.getenv("GITHUB_REPOSITORY")):
        raise RuntimeError("REPO_VISIBILITY or GITHUB_REPOSITORY is required for non-public visibility")
    data = github_get(f"/repos/{repo}", token=token)
    if not isinstance(data, dict) or not (repo_visibility := (data.get("visibility") or "").lower()):
        raise RuntimeError(f"Could not resolve repository visibility for {repo}")
    return repo_visibility


def parse_visibility(visibility_input, repo_visibility, token=None):
    """Parse and validate repository visibility settings."""
    stripped = [v.strip() for v in visibility_input.lower().split(",") if v.strip()]

    if invalid := [v for v in stripped if v not in VALID_VISIBILITIES]:
        print(f"⚠️  Invalid visibility values: {', '.join(invalid)} - ignoring")

    visibility_list = list(dict.fromkeys(v for v in stripped if v in VALID_VISIBILITIES))
    if not visibility_list:
        print("⚠️  No valid visibility values, defaulting to 'public'")
        return ["public"]

    if visibility_list != ["public"] and resolve_repo_visibility(
        visibility_input, repo_visibility, token=token
    ) not in {
        "private",
        "internal",
    }:
        print("⚠️  Security: Public repo cannot inspect non-public repos. Restricting to public only.")
        return ["public"]

    return visibility_list


def get_repo_filter(visibility_list):
    """Return filtering strategy for repository visibility."""
    filter_set = {"public", "private", "internal"} if "all" in visibility_list else set(visibility_list)
    return {"filter": filter_set, "str": "all" if "all" in visibility_list else ", ".join(sorted(visibility_list))}


def format_repo_heading(repo_name, repo_url):
    """Format a repository section heading for GitHub report Markdown."""
    return f"## 📦 [{repo_name.rsplit('/', 1)[-1]}]({repo_url})"


def github_get(path, params=None, token=None, allow_skip=False):
    """Fetch JSON from the GitHub REST API."""
    token = token or os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GH_TOKEN or GITHUB_TOKEN is required")

    url = f"https://api.github.com{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as e:
            if e.code in {500, 502, 503, 504} and attempt < 2:
                time.sleep(2**attempt)
                continue
            body = e.read().decode(errors="ignore").lower()
            rate_limited = e.code == 403 and (e.headers.get("X-RateLimit-Remaining") == "0" or "rate limit" in body)
            if allow_skip and e.code in {403, 404} and not rate_limited:
                print(f"Skipping {path}: {e.code}")
                return None
            raise
        except (urllib.error.URLError, http.client.IncompleteRead, socket.timeout, TimeoutError, ConnectionError):
            if attempt == 2:  # a dropped connection or truncated body on a large runs page is transient
                raise
            time.sleep(2**attempt)


def paginate(path, params=None, key=None, max_pages=100, token=None, allow_skip=False, stop=None):
    """Collect paginated GitHub API results, stopping early once `stop(item)` matches."""
    items = []
    for page in range(1, max_pages + 1):
        data = github_get(path, {**(params or {}), "per_page": 100, "page": page}, token=token, allow_skip=allow_skip)
        if not data:
            break
        page_items = data[key] if key else data
        items.extend(page_items)
        if len(page_items) < 100 or (stop and any(stop(item) for item in page_items)):
            break
        time.sleep(0.2)
    return items


def collect_failed_actions(
    org="ultralytics", visibility="public", repo_visibility="public", max_run_pages=3, days=1, token=None
):
    """Collect each workflow's newest failed run, per trigger, on a non-archived repo's default branch unless a later
    run of the same workflow and trigger passed.
    """
    window = {"created": f">={datetime.now(timezone.utc) - timedelta(days=days):%Y-%m-%dT%H:%M:%SZ}"} if days else {}
    filter_config = get_repo_filter(parse_visibility(visibility, repo_visibility, token=token))
    repos = [
        r
        for r in paginate(f"/orgs/{org}/repos", {"type": "all"}, token=token)
        if not r.get("archived") and (not filter_config["filter"] or r["visibility"].lower() in filter_config["filter"])
    ]
    failures = []
    for repo in repos:
        full_name = repo["full_name"]
        branch = repo.get("default_branch") or "main"

        def is_own_run(run, target=full_name):
            return (run.get("head_repository") or {}).get("full_name") == target

        # GitHub filters runs by one status per request; asking only for failures covers the whole window of a busy repo.
        # A fork's PR from its own default branch matches the branch filter too, so only the repository's own runs count
        runs = [
            run
            for status in sorted(FAILED_CONCLUSIONS)
            for run in paginate(
                f"/repos/{full_name}/actions/runs",
                {"branch": branch, "status": status, **window},
                key="workflow_runs",
                max_pages=max_run_pages,
                token=token,
                allow_skip=True,
            )
            if is_own_run(run)
        ]
        failed = {(run["workflow_id"], run["event"]): run for run in sorted(runs, key=lambda run: run["created_at"])}
        for (workflow_id, event), run in sorted(failed.items()):
            # Only a later success from this repository clears a failure (never a fork PR run or skipped run)
            passed = paginate(
                f"/repos/{full_name}/actions/workflows/{workflow_id}/runs",
                {"branch": branch, "event": event, "status": "success", "created": f">{run['created_at']}"},
                key="workflow_runs",
                token=token,
                allow_skip=True,
                stop=is_own_run,
            )
            if any(is_own_run(r) for r in passed):
                continue
            failures.append(
                {
                    "repo": full_name,
                    "repo_url": repo.get("html_url") or f"https://github.com/{full_name}",
                    "visibility": repo.get("visibility", "private" if repo.get("private") else "public"),
                    "workflow": run.get("name") or run.get("display_title") or "Workflow",
                    "event": run.get("event") or "unknown",
                    "branch": branch,
                    "run_number": run.get("run_number"),
                    "failed_at": run.get("updated_at") or run.get("created_at") or "",
                    "sha": (run.get("head_sha") or "")[:7],
                    "title": run.get("display_title") or "",
                    "url": run.get("html_url"),
                }
            )
    return sorted(failures, key=lambda x: (x["repo"].lower(), x["workflow"].lower()))


def format_report(failures, org="ultralytics"):
    """Format failed workflow runs as Markdown."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Failed Default Branch Actions",
        "",
        f"Failed workflow runs on default branches for `{org}` repositories as of {now}.",
        "",
    ]
    if not failures:
        return "\n".join([*lines, "No failed default-branch workflow runs found."]) + "\n"

    grouped = defaultdict(list)
    for f in failures:
        grouped[f["repo"]].append(f)
    event_counts = Counter(f.get("event") or "unknown" for f in failures)
    lines.extend(
        [
            f"**{len(failures)} failing default-branch workflow {'run' if len(failures) == 1 else 'runs'}** across **{len(grouped)} {'repository' if len(grouped) == 1 else 'repositories'}**.",
            "**By Event:** " + " | ".join(f"`{ev}` {event_counts[ev]}" for ev in sorted(event_counts)),
        ]
    )
    for repo, repo_failures in grouped.items():
        lines.extend(["", format_repo_heading(repo, repo_failures[0].get("repo_url") or f"https://github.com/{repo}")])
        for f in repo_failures:
            failed_at = f["failed_at"].replace("T", " ").replace("Z", " UTC")
            details = (f" @ `{f['sha']}`" if f["sha"] else "") + (f" - {f['title']}" if f["title"] else "")
            lines.append(
                f"- **{f['workflow']}** (`{f.get('event') or 'unknown'}`) on `{f['branch']}` "
                f"failed at {failed_at}{details}. [Run #{f['run_number']}]({f['url']})"
            )
    return "\n".join(lines) + "\n"


def run(repo_visibility=None):
    """Write failed Actions report to stdout and the GitHub step summary."""
    org = os.getenv("ORG", "ultralytics")
    max_run_pages = int(os.getenv("MAX_RUN_PAGES", "3"))
    days = int(os.getenv("REPORT_DAYS", "1"))
    report = format_report(
        collect_failed_actions(
            org,
            visibility=os.getenv("VISIBILITY", "public"),
            repo_visibility=os.getenv("REPO_VISIBILITY") if repo_visibility is None else repo_visibility,
            max_run_pages=max_run_pages,
            days=days,
        ),
        org,
    )
    print(report)
    if summary_file := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write("\n" + report)


if __name__ == "__main__":
    run()
