# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import re
from datetime import datetime, timezone

from .utils import ACTIONS_CREDIT, GITHUB_API_URL, Action
from .utils.common_utils import CODE_PATTERN

# Configuration
RUN_CI_KEYWORD = "@ultralytics/run-ci"
RUN_ALL_KEYWORD = "@ultralytics/run-all"
RUN_DOCKER_KEYWORD = "@ultralytics/run-docker"
WORKFLOW_FILES = {
    RUN_CI_KEYWORD: ["ci.yml"],
    RUN_ALL_KEYWORD: ["ci.yml", "docker.yml"],
    RUN_DOCKER_KEYWORD: ["docker.yml"],
}


def get_pr_branch(event) -> tuple[str, str | None]:
    """Gets the PR branch name, creating a temp branch from the PR head SHA for forks."""
    pr_number = event.event_data["issue"]["number"]
    pr_data = event.get_repo_data(f"pulls/{pr_number}")
    head = pr_data.get("head", {})

    # Check if PR is from a fork (including deleted forks, where head["repo"] is None)
    if (head.get("repo") or {}).get("id") != pr_data["base"]["repo"]["id"]:
        if not (head_sha := head.get("sha")):
            raise ValueError(f"Could not determine head SHA for PR #{pr_number}")
        temp_branch = f"temp-ci-{pr_number}"  # stable per PR so CI concurrency groups can supersede older runs
        refs_url = f"{GITHUB_API_URL}/repos/{event.repository}/git/refs"
        response = event.post(
            refs_url,
            json={"ref": f"refs/heads/{temp_branch}", "sha": head_sha},
            expected_status=[201, 422],
            hard=True,
        )
        if response.status_code == 422:  # leftover temp branch from an interrupted run: force-update to head_sha
            event.patch(f"{refs_url}/heads/{temp_branch}", json={"sha": head_sha, "force": True}, hard=True)
        return temp_branch, temp_branch

    if not head.get("ref"):
        raise ValueError(f"Could not determine head ref for PR #{pr_number}")
    return head["ref"], None


def trigger_and_get_workflow_info(
    event, branch: str, workflow_files: list[str], temp_branch: str | None = None, inputs: dict | None = None
) -> list[dict]:
    """Triggers workflows with optional workflow_dispatch inputs and returns their information, deleting temp branch if
    provided.
    """
    repo = event.repository
    results = []

    try:
        for file in workflow_files:
            result = {
                "name": file.replace(".yml", "").title(),
                "file": file,
                "url": f"https://github.com/{repo}/actions/workflows/{file}",
                "run_number": None,
            }
            response = event.post(
                f"{GITHUB_API_URL}/repos/{repo}/actions/workflows/{file}/dispatches",
                json={"ref": branch, "return_run_details": True, **({"inputs": inputs} if inputs else {})},
            )
            if response.status_code != 200:
                try:
                    result["error"] = response.json().get("message", "workflow dispatch failed")
                except ValueError:  # an outage answers with an HTML or plain-text page
                    result["error"] = f"HTTP {response.status_code}: {response.text[:300]}"
            else:
                run = response.json()
                result["url"] = run["html_url"]
                # A just-dispatched run reaches the API asynchronously, so retry 404 via Action._request
                if (response := event.get(run["run_url"], retry_statuses=(404,))).status_code == 200:
                    run = response.json()
                    result["name"] = run.get("name", result["name"])
                    result["run_number"] = run.get("run_number")
            results.append(result)
    finally:
        # Always delete temp branch even if workflow collection fails
        if temp_branch:
            event.delete(f"{GITHUB_API_URL}/repos/{repo}/git/refs/heads/{temp_branch}")

    return results


def update_comment(event, comment_body: str, command: str, triggered_actions: list[dict], index: int):
    """Updates the comment with workflow information."""
    if not triggered_actions:
        return

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    failed = all(action.get("error") for action in triggered_actions)
    status = "No GitHub Actions workflows were started" if failed else "Actions triggered"
    summary = f"""

## ⚡ Actions Trigger

{ACTIONS_CREDIT}

{status} via `{command}` at {timestamp}.<br>
Commands: `{RUN_ALL_KEYWORD}`, `{RUN_CI_KEYWORD}`, `{RUN_DOCKER_KEYWORD}`.

"""

    for action in triggered_actions:
        if error := action.get("error"):
            guidance = (
                f"If the PR branch was deleted, restore it or open a new PR from an existing branch, "
                f"then run `{command}` again."
                if "no ref found" in error.lower()
                else f"Check the workflow dispatch configuration and permissions, then run `{command}` again."
            )
            summary += (
                f"* ❌ [{action['name']}]({action['url']}): `{action['file']}` failed because `{error}`. {guidance}\n"
            )
        else:
            run_info = f" run {action['run_number']}" if action["run_number"] else ""
            summary += f"* ✅ [{action['name']}]({action['url']}): `{action['file']}`{run_info}\n"

    new_body = (comment_body[:index] + summary + comment_body[index + len(command) :]).strip()
    comment_id = event.event_data["comment"]["id"]
    event.patch(f"{GITHUB_API_URL}/repos/{event.repository}/issues/comments/{comment_id}", json={"body": new_body})


def main(*args, **kwargs):
    """Handles triggering workflows from PR comments."""
    event = Action(*args, **kwargs)

    # Only process new comments on PRs
    if (
        event.event_name != "issue_comment"
        or "pull_request" not in event.event_data.get("issue", {})
        or event.event_data.get("action") != "created"
    ):
        return

    comment_body = event.event_data["comment"].get("body") or ""
    username = (event.event_data["comment"].get("user") or {}).get("login") or ""
    code = [m.span() for m in CODE_PATTERN.finditer(comment_body)]
    command, idx = next(
        (
            (kw, m.start())
            for kw in WORKFLOW_FILES
            for m in re.finditer(re.escape(kw), comment_body)
            if not any(start <= m.start() < end for start, end in code)
        ),
        (None, -1),
    )
    if not command or not event.is_org_member(username, live=True):
        return

    # Get branch, trigger workflows, and update comment
    event.toggle_eyes_reaction(True)
    try:
        branch, temp_branch = get_pr_branch(event)
        print(f"Triggering workflows on branch: {branch}" + (" (temp)" if temp_branch else ""))
        triggered_actions = trigger_and_get_workflow_info(event, branch, WORKFLOW_FILES[command], temp_branch)
        update_comment(event, comment_body, command, triggered_actions, idx)
    finally:
        event.toggle_eyes_reaction(False)


if __name__ == "__main__":
    main()
