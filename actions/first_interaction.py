# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

from . import review_pr
from .utils import (
    ACTIONS_CREDIT,
    GITHUB_API_URL,
    SUMMARY_MARKER,
    Action,
    filter_labels,
    format_skipped_files_dropdown,
    get_pr_open_response,
    get_response,
    json_schema_format,
    remove_html_comments,
)
from .utils.common_utils import check_links_in_string

BLOCK_USER = os.getenv("BLOCK_USER", "false").lower() == "true"
AUTO_LABELS = os.getenv("LABELS", "true").lower() == "true"
AUTO_PR_SUMMARY = os.getenv("SUMMARY", "true").lower() == "true"
AUTO_PR_REVIEW = os.getenv("REVIEW", "true").lower() == "true"


def get_pr_first_comment_template(repository: str, username: str) -> str:
    """Return the required contributor guidance for new pull requests."""
    return f"""👋 Hello @{username}, thank you for submitting a `{repository}` 🚀 PR! This automated message confirms your contribution was received, and an Ultralytics engineer will assist with the review. To ensure a seamless integration of your work, please review the following checklist:

- ✅ **Define a Purpose**: Clearly explain the purpose of your fix or feature in your PR description, and link to any [relevant issues](https://github.com/{repository}/issues). Ensure your commit messages are clear, concise, and adhere to the project's conventions.
- ✅ **Synchronize with Source**: Confirm your PR is synchronized with the `{repository}` `main` branch. If it's behind, update it by clicking the 'Update branch' button or by running `git pull` and `git merge main` locally.
- ✅ **Ensure CI Checks Pass**: Verify all Ultralytics [Continuous Integration (CI)](https://docs.ultralytics.com/help/CI) checks are passing. If any checks fail, please address the issues.
- ✅ **Update Documentation**: Update the relevant [documentation](https://docs.ultralytics.com) for any new or modified features.
- ✅ **Add Tests**: If applicable, include or update tests to cover your changes, and confirm that all tests are passing.
- ✅ **Sign the CLA**: Please ensure you have signed our [Contributor License Agreement](https://docs.ultralytics.com/help/CLA) if this is your first Ultralytics PR; the CLA check will comment with signing instructions if needed.
- ✅ **Minimize Changes**: Limit your changes to the **minimum** necessary for your bug fix or feature addition. _"It is not daily increase but daily decrease, hack away the unessential. The closer to the source, the less wastage there is."_ — Bruce Lee

For more guidance, please refer to our [Contributing Guide](https://docs.ultralytics.com/help/contributing). Don't hesitate to leave a comment if you have any questions. Thank you for contributing to Ultralytics! 🚀"""


def apply_and_check_labels(event, number, node_id, issue_type, username, labels, repo_labels=None) -> bool:
    """Applies repository labels offered to the model and handles an Alert label; returns True when flagged."""
    if not labels:
        print("No relevant labels found or applied.")
        return False

    print(f"Applying labels: {labels}")
    event.apply_labels(number, node_id, labels, issue_type, repo_labels=repo_labels)
    if any(label.lower() == "alert" for label in labels) and not event.is_org_member(username):
        event.handle_alert(number, node_id, issue_type, username, block=BLOCK_USER)
        return True
    return False


def get_event_content(event) -> tuple[int, str, str, str, str, str, str]:
    """Extracts key information from GitHub event data for issues, pull requests, or discussions."""
    event_map = {
        "issues": ("issue", "issue"),
        "pull_request": ("pull_request", "pull request"),
        "pull_request_target": ("pull_request", "pull request"),
        "discussion": ("discussion", "discussion"),
    }
    if event.event_name not in event_map:
        raise ValueError(f"Unsupported event type: {event.event_name}")
    key, issue_type = event_map[event.event_name]
    item = event.event_data[key]
    return (
        item["number"],
        item.get("node_id") or item.get("id"),
        item["title"],
        remove_html_comments(item.get("body") or ""),
        item["user"]["login"],
        issue_type,
        event.event_data["action"],
    )


def get_first_interaction_response(
    event,
    issue_type: str,
    title: str,
    body: str,
    username: str,
    available_labels: dict,
    current_labels: list,
    repository_context: str,
) -> dict:
    """Generate labels and a first response for an issue or discussion in one LLM call."""
    issue_discussion_response = f"""
👋 Thanks @{username} for opening this `{event.repository}` {issue_type}. This is an automated first response; an Ultralytics engineer will assist soon.
"""

    configured_example = os.getenv("FIRST_ISSUE_RESPONSE")
    example = configured_example or issue_discussion_response
    org_name, repo_name = event.repository.split("/")
    filtered_labels = filter_labels(available_labels, current_labels)
    labels_str = "\n".join(f"- {name}: {description}" for name, description in filtered_labels.items())

    prompt = f"""Process the new GitHub {issue_type} below and return labels plus a first response.

CONTEXT:
- Repository: {repo_name}
- Organization: {org_name}
- Repository metadata: {repository_context or "No additional metadata provided."}
- User: {username}

LABELS:
- Select 0-3 labels only from the available names below; descriptions are authoritative
- Use Alert only with high confidence for spam, abuse, or illegal content
- Use bug only when the report describes concrete incorrect behavior with enough evidence to investigate; do not require a particular language, package manager, or reproduction format
- Do not repeat a current label or guess from the repository name alone

AVAILABLE LABELS:
{labels_str}

FIRST RESPONSE:
- Acknowledge the concrete request or failure in the opening sentence without merely restating the title
- Ask only for specific information that is materially missing; do not repeat a generic checklist or request details already supplied
- For bugs, missing evidence may include minimal reproduction steps, observed and expected behavior, relevant environment/toolchain/dependency versions, and focused logs
- For feature requests, ask at most one question that would materially change scope or behavior
- Do not diagnose a cause, claim a resolution or answer a usage question: you cannot see the docs or the code
- Stay repository- and technology-aware; never assume Python, pip, PyPI, a branch name, or a release process
- State that this is automated and an Ultralytics engineer will assist soon
- {"Use the configured example as authoritative repository guidance; retain only instructions and links relevant to this report, and condense repetition" if configured_example else "Use at most 140 words"}
- Do not add a heading, sign-off, or external links not present in the configured example

EXAMPLE {issue_type.upper()} RESPONSE:
{example}

{issue_type.upper()} TITLE:
{title}

{issue_type.upper()} DESCRIPTION:
{body[:16000]}

Return the labels and final comment only.
"""
    messages = [
        {
            "role": "system",
            "content": f"You are an Ultralytics AI assistant responding to GitHub {issue_type}s for {org_name}.",
        },
        {"role": "user", "content": prompt},
    ]
    response = get_response(
        messages,
        text_format=json_schema_format(
            "first_interaction",
            {"labels": {"type": "array", "items": {"type": "string"}}, "first_comment": {"type": "string"}},
        ),
    )
    response["first_comment"] = check_links_in_string(
        response.get("first_comment", "").replace(" @giscus[bot]", ""), replace=True
    )
    available = {name.lower(): name for name in filtered_labels}
    response["labels"] = [
        available[label.lower()] for label in response.get("labels", []) if label.lower() in available
    ]
    return response


def main(*args, **kwargs):
    """Executes auto-labeling and custom response generation for new GitHub issues, PRs, and discussions."""
    event = Action(*args, **kwargs)
    if event.should_skip_llm():
        return

    number, node_id, title, body, username, issue_type, action = get_event_content(event)
    if action not in ({"opened"} if issue_type == "pull request" else {"opened", "created"}):
        return
    if issue_type == "pull request" and event.should_skip_pr_author():
        return
    if username == event.get_username():  # its own issues, such as fuzz reports, get no greeting or labels
        return

    available_labels = (
        event.paginate(f"{GITHUB_API_URL}/repos/{event.repository}/labels", hard=True) if AUTO_LABELS else []
    )
    label_descriptions = {label["name"]: label.get("description") or "" for label in available_labels}
    repository_data = event.event_data.get("repository", {})
    repository_context = "; ".join(
        str(value)
        for value in (
            repository_data.get("description"),
            f"primary language: {repository_data['language']}" if repository_data.get("language") else None,
            f"default branch: {repository_data['default_branch']}" if repository_data.get("default_branch") else None,
        )
        if value
    )

    # Use unified PR open response for new PRs (summary + labels + first comment in 1 API call)
    if issue_type == "pull request" and action == "opened":
        diff = event.get_pr_diff()  # also reloads the PR, which its author may have closed since opening it
        if event.pr.get("state") != "open":
            print(f"Skipping: PR state is {event.pr.get('state')}")
            return
        title, body = event.pr["title"], remove_html_comments(event.pr.get("body") or "")
        summarize = AUTO_PR_SUMMARY and not diff[0].startswith("ERROR:")
        member = event.is_org_member(username)
        described = sum(not char.isspace() for char in body) >= 30
        review = None
        # Only a PR without a description waits for its summary, and an outside one for the label that flags its content
        if AUTO_PR_REVIEW and member and described:
            review = ThreadPoolExecutor(1).submit(review_pr.run_review, event, title, body)
        try:
            if summarize or AUTO_LABELS:
                print(f"Processing PR open by @{username} with unified API call...")
                response = get_pr_open_response(
                    event.repository,
                    diff,
                    title,
                    username,
                    label_descriptions,
                    body,
                    repository_context,
                    summarize=summarize,
                    current_labels=[label["name"] for label in event.pr.get("labels", [])],
                )

                if summarize and (summary := response.get("summary")):
                    print("Updating PR description with summary...")
                    sha = event.pr["head"]["sha"]
                    commit = f"[`{sha[:7]}`](https://github.com/{event.repository}/commit/{sha})"
                    summary = (
                        f"{SUMMARY_MARKER}\n\n{ACTIONS_CREDIT} <sub>· Opening revision {commit}</sub>\n\n{summary}"
                    )
                    event.update_pr_description(
                        number,
                        summary + format_skipped_files_dropdown(response.get("skipped_files", [])),
                        fallback_description=event.pr.get("body") or "",
                    )
                    if not described:
                        body = f"{body.rstrip()}\n\n{summary}".lstrip()

                if AUTO_LABELS:
                    if apply_and_check_labels(
                        event, number, node_id, issue_type, username, response.get("labels", []), available_labels
                    ):
                        return  # flagged: no greeting or review on hidden content
                    if not member:  # team members need no contributor checklist
                        print("Adding first interaction comment...")
                        event.add_comment(
                            number, node_id, get_pr_first_comment_template(event.repository, username), issue_type
                        )
        finally:
            if review:
                review.result()  # raises what the review raised, chained to a failure above

        if AUTO_PR_REVIEW and not review:
            print("Starting automatic PR review...")
            review_pr.run_review(event, title, body)
        return

    # Handle issues and discussions (NOT PRs)
    item = event.event_data.get(issue_type, {}) or {}
    current_labels = [label["name"].lower() for label in item.get("labels", [])]
    response = get_first_interaction_response(
        event, issue_type, title, body, username, label_descriptions, current_labels, repository_context
    )
    if apply_and_check_labels(
        event, number, node_id, issue_type, username, response.get("labels", []), available_labels
    ):
        return  # flagged: no greeting on hidden content
    if (custom_response := response.get("first_comment")) and not event.is_org_member(username):
        event.add_comment(number, node_id, custom_response, issue_type)  # team members need no "engineer will assist"


if __name__ == "__main__":
    main()
