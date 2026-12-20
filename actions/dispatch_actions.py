# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import base64
import os
import re
import time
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
IGNORED_PATTERN = re.compile(rf"{CODE_PATTERN.pattern}|^[ \t]*>[^\n]*|<!--.*?-->", re.DOTALL | re.MULTILINE)


def _mask_ignored(text: str) -> str:
    """Replace code blocks, inline code, blockquotes, and HTML comments with equal-length spaces."""
    return IGNORED_PATTERN.sub(lambda m: " " * len(m.group(0)), text)


def get_pr_branch(event) -> tuple[str, str | None]:
    """Gets the PR branch name, creating temp branch for forks, returning (branch, temp_branch_to_delete)."""
    import subprocess
    import tempfile

    pr_number = event.event_data["issue"]["number"]
    pr_data = event.get_repo_data(f"pulls/{pr_number}")
    head = pr_data.get("head", {})

    # Check if PR is from a fork (including deleted forks, where head["repo"] is None)
    if (head.get("repo") or {}).get("id") != pr_data["base"]["repo"]["id"]:
        # Create temp branch in base repo from GitHub's immutable PR ref (works for private and deleted forks too)
        temp_branch = f"temp-ci-{pr_number}"  # stable per PR so CI concurrency groups can supersede older runs
        base_repo = event.repository
        token = event.token
        if not token:
            raise ValueError("A GitHub token is required to push the temporary branch")

        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        git_env = {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {auth}",
        }
        base_url = f"https://github.com/{base_repo}.git"

        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_dir = os.path.join(tmp_dir, "repo")
            try:
                subprocess.run(
                    ["git", "clone", "--depth", "1", base_url, repo_dir], check=True, capture_output=True, env=git_env
                )
                subprocess.run(
                    ["git", "fetch", "origin", f"refs/pull/{pr_number}/head:refs/heads/{temp_branch}"],
                    cwd=repo_dir,
                    check=True,
                    capture_output=True,
                    env=git_env,
                )
                subprocess.run(
                    ["git", "push", "--force", "origin", temp_branch],
                    cwd=repo_dir,
                    check=True,
                    capture_output=True,
                    env=git_env,
                )
            except subprocess.CalledProcessError as e:
                stderr = e.stderr.decode(errors="replace") if e.stderr else "No stderr output"
                stderr = stderr.replace(token, "***TOKEN***").replace(auth, "***TOKEN***")
                raise RuntimeError(
                    f"Failed to create tmp branch from fork (exit code {e.returncode}): {stderr}"
                ) from None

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
                for delay in (0, 2, 4, 8):  # a just-dispatched run reaches the API asynchronously
                    time.sleep(delay)
                    if (response := event.get(run["run_url"])).status_code == 200:
                        break
                if response.status_code == 200:
                    run = response.json()
                    result["name"] = run.get("name", result["name"])
                    result["run_number"] = run.get("run_number")
            results.append(result)
    finally:
        # Always delete temp branch even if workflow collection fails
        if temp_branch:
            event.delete(f"{GITHUB_API_URL}/repos/{repo}/git/refs/heads/{temp_branch}")

    return results


def update_comment(event, comment_body: str, command: str, triggered_actions: list[dict]):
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

    idx = _mask_ignored(comment_body).find(command)
    new_body = (
        comment_body[:idx] + summary + comment_body[idx + len(command) :]
        if idx != -1
        else f"{comment_body.rstrip()}{summary}"
    ).strip()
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

    # Mask code blocks/spans, blockquotes, and HTML comments so quoted commands never trigger workflows
    comment_body = event.event_data["comment"].get("body") or ""
    username = (event.event_data["comment"].get("user") or {}).get("login") or ""
    masked = _mask_ignored(comment_body)

    command = next((keyword for keyword in WORKFLOW_FILES if keyword in masked), None)
    if not command or not event.is_org_member(username):
        return

    # Get branch, trigger workflows, and update comment
    event.toggle_eyes_reaction(True)
    try:
        branch, temp_branch = get_pr_branch(event)
        print(f"Triggering workflows on branch: {branch}" + (" (temp)" if temp_branch else ""))
        triggered_actions = trigger_and_get_workflow_info(event, branch, WORKFLOW_FILES[command], temp_branch)
        update_comment(event, comment_body, command, triggered_actions)
    finally:
        event.toggle_eyes_reaction(False)


if __name__ == "__main__":
    main()
