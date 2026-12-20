# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

# /// script
# requires-python = ">=3.8"
# dependencies = [
#   "requests==2.32.4; python_version < '3.10'",
#   "requests==2.33.0; python_version >= '3.10'",
# ]
# ///

from __future__ import annotations

import base64
import json
import os
import re
import time

from actions.utils import GITHUB_API_URL, Action

CLA_REPOSITORY = "ultralytics/cla"
CLA_PATH = "signatures/version1/cla.json"
CLA_BRANCH = "cla-signatures"
CLA_DOCUMENT = "https://docs.ultralytics.com/help/CLA"
SIGN_COMMENT = "I have read the CLA Document and I sign the CLA"
SIGN_TEXT = SIGN_COMMENT.casefold()
SIGN_STRIP = " \t*_`\"'.!,;:✅"  # whitespace, markdown emphasis, quotes, punctuation and ✅ around a signature line
COMMENT_MARKER = "<!-- ultralytics-cla -->"
LEGACY_MARKER = "CLA Assistant Lite bot"
BOT_LOGIN = "github-actions[bot]"
ALLOWLIST = frozenset(
    ("copilot", "dependabot[bot]", "github-actions[bot]", "pre-commit-ci[bot]", "ultralyticsassistant")
)
TRANSIENT_STATUS = (429, 500, 502, 503, 504)
IGNORED_BODY = re.compile(
    r"<!--.*?(?:-->|\Z)|^[ \t>]*(`{3,})[^`\n]*\n.*?(?:^[ \t>]*\1`*[ \t\r]*$|\Z)|^[ \t>]*(~{3,})[^\n]*\n.*?(?:^[ \t>]*\2~*[ \t\r]*$|\Z)",
    re.DOTALL | re.MULTILINE,
)


def _allowed(login: str) -> bool:
    """Return whether a GitHub login matches the configured bot allowlist."""
    return login.casefold() in ALLOWLIST


def _retry_delay(response, attempt: int) -> float:
    """Return backoff seconds from Retry-After when numeric, else exponential backoff."""
    try:
        return float(response.headers["Retry-After"])
    except (KeyError, TypeError, ValueError):
        return float(2**attempt)


def _request(action: Action, method: str, url: str, retry_statuses=(), **kwargs):
    """Send a GitHub request, retrying only caller-specific statuses beyond Action's session retries."""
    for attempt in range(4):
        response = getattr(action, method)(url, **kwargs)
        if response.status_code not in retry_statuses:
            response.raise_for_status()
            return response
        if attempt < 3:
            time.sleep(_retry_delay(response, attempt))
    response.raise_for_status()


def _paginate(action: Action, url: str, key=None, retry_statuses=()) -> list[dict]:
    """Fetch every page from a GitHub REST collection."""
    items = []
    for page in range(1, 102):  # one page past 10,000 so an exact 10,000-item collection finishes cleanly
        response = _request(action, "get", url, retry_statuses=retry_statuses, params={"per_page": 100, "page": page})
        payload = response.json()
        page_items = payload[key] if key else payload
        items.extend(page_items)
        if len(page_items) < 100:
            return items
    raise RuntimeError(f"GitHub collection exceeded 10,000 items: {url}")


def _contributors(action: Action, number: int) -> list[dict]:
    """Return the PR opener and every unique commit author."""
    contributors = {}
    pr = _request(action, "get", f"{GITHUB_API_URL}/repos/{action.repository}/pulls/{number}").json()
    opener = pr["user"]
    if not _allowed(opener["login"]):
        contributors[opener["id"]] = {"id": opener["id"], "name": opener["login"]}

    head = pr["head"]["sha"]
    if pr["commits"] <= 100:  # One snapshot, readable with the workflow's pull-requests permission.
        page = _request(action, "get", pr["commits_url"], params={"per_page": 100})
        commits = page.json()
        if "next" in page.links or (commits and commits[-1]["sha"] != head):
            raise RuntimeError("GitHub returned commits for a different PR head")
    else:  # Paginate immutable SHAs: a push cannot mix pages; retry brief 404 while a fork commit propagates.
        url = f"{GITHUB_API_URL}/repos/{action.repository}/compare/{pr['base']['sha']}...{head}"
        commits = _paginate(action, url, "commits", retry_statuses=(404,))
    if len(commits) != pr["commits"]:
        raise RuntimeError(f"GitHub returned {len(commits)} of {pr['commits']} PR commits")
    for commit in commits:
        author = commit["commit"].get("author") or {}
        user = commit.get("author")
        if user and not _allowed(user["login"]):
            contributors[user["id"]] = {"id": user["id"], "name": user["login"]}
        elif not user:
            name = f"{author.get('name', '')} <{author.get('email', '')}>".strip()
            contributors[f"unknown:{name}"] = {"id": None, "name": name}
    return list(contributors.values())


def _ledger(action: Action) -> tuple[dict, str]:
    """Read and validate the existing central signature ledger, falling back to the Git Blobs API above 1 MB."""
    url = f"{GITHUB_API_URL}/repos/{CLA_REPOSITORY}/contents/{CLA_PATH}"
    payload = _request(action, "get", url, params={"ref": CLA_BRANCH}).json()
    encoded = payload.get("content")
    if not encoded or payload.get("encoding") == "none":  # Contents API omits >1 MB; Blobs API serves 100 MB
        encoded = _request(action, "get", f"{GITHUB_API_URL}/repos/{CLA_REPOSITORY}/git/blobs/{payload['sha']}").json()[
            "content"
        ]
    content = json.loads(base64.b64decode(encoded))
    if not isinstance(content.get("signedContributors"), list):
        raise TypeError("CLA signature ledger has an invalid schema")
    return content, payload["sha"]


def _comments(action: Action, number: int) -> list[dict]:
    """Return every PR comment."""
    return _paginate(action, f"{GITHUB_API_URL}/repos/{action.repository}/issues/{number}/comments")


def _record(comment: dict, action: Action, number: int) -> dict:
    """Convert a signing comment to the established ledger schema."""
    user = comment["user"]
    return {
        "name": user["login"],
        "id": user["id"],
        "comment_id": comment["id"],
        "created_at": comment["created_at"],
        "repoId": action.event_data["repository"]["id"],
        "pullRequestNo": number,
    }


def _persist(action: Action, records: list[dict], source: Action, number: int) -> None:
    """Merge new signatures into the ledger with optimistic concurrency."""
    url = f"{GITHUB_API_URL}/repos/{CLA_REPOSITORY}/contents/{CLA_PATH}"
    for attempt in range(4):
        content, sha = _ledger(action)
        signed_ids = {row["id"] for row in content["signedContributors"]}
        additions = [row for row in records if row["id"] not in signed_ids]
        if not additions:
            return
        content["signedContributors"].extend(additions)
        names = ", ".join(f"@{row['name']}" for row in additions)
        response = action.put(
            url,
            json={
                "message": f"{names} signed the CLA in {source.repository}#{number}",
                "content": base64.b64encode(json.dumps(content, indent=2).encode()).decode(),
                "sha": sha,
                "branch": CLA_BRANCH,
            },
        )
        if response.status_code in (200, 201):
            return
        if response.status_code != 409:  # Action's session already retries transient PUT 429/5xx
            response.raise_for_status()
        if attempt < 3:
            time.sleep(0.5 * (attempt + 1))
    response.raise_for_status()


def _comment_body(signed: list[dict], unsigned: list[dict], unknown: list[dict]) -> str:
    """Build the single CLA status comment."""
    if not unsigned and not unknown:
        return f"{COMMENT_MARKER}\nAll Contributors have signed the CLA. ✅"
    names = "\n".join(f"- {'✅' if user in signed else '❌'} @{user['name']}" for user in signed + unsigned)
    if unknown:
        names += "\n" + "\n".join(
            f"- ❌ `{' '.join(user['name'].replace('`', '').split())}` commit email is not linked to a GitHub account: "
            "add it at https://github.com/settings/emails or amend the commit author"
            for user in unknown
        )
    return f"""{COMMENT_MARKER}
Thank you for your contribution. Before it can be accepted, every contributor must sign our [Contributor License Agreement]({CLA_DOCUMENT}) by posting this exact comment:

> {SIGN_COMMENT}

{names}
"""


def _status_comments(comments: list[dict]) -> list[dict]:
    """Return the bot-owned CLA status comments."""
    return [
        comment
        for comment in comments
        if (comment.get("user") or {}).get("login") == BOT_LOGIN
        and (COMMENT_MARKER in (comment.get("body") or "") or LEGACY_MARKER in (comment.get("body") or ""))
    ]


def _update_comment(action: Action, number: int, comments: list[dict], body: str) -> None:
    """Create or update one bot-owned CLA status comment."""
    if not (existing := _status_comments(comments)):
        response = action.post(
            f"{GITHUB_API_URL}/repos/{action.repository}/issues/{number}/comments", json={"body": body}
        )
        if response.status_code == 201:
            return
        if not (existing := _status_comments(_comments(action, number))):
            response.raise_for_status()
            raise RuntimeError("GitHub did not return the created CLA status comment")
    if existing[0].get("body") != body:
        _request(
            action,
            "patch",
            f"{GITHUB_API_URL}/repos/{action.repository}/issues/comments/{existing[0]['id']}",
            retry_statuses=TRANSIENT_STATUS,
            json={"body": body},
        )


def _rerun_pr_check(action: Action, number: int) -> None:
    """Rerun the PR-head CLA workflow after a successful issue-comment signature."""
    if action.event_name != "issue_comment":
        return
    head = _request(action, "get", f"{GITHUB_API_URL}/repos/{action.repository}/pulls/{number}").json()["head"]
    head_repo = (head.get("repo") or {}).get("full_name")
    workflow = os.environ["GITHUB_WORKFLOW_REF"].rsplit("@", 1)[0].rsplit("/", 1)[-1]  # numeric id or bare filename
    url = f"{GITHUB_API_URL}/repos/{action.repository}/actions/workflows/{workflow}/runs"
    runs = _request(
        action,
        "get",
        url,
        params={"branch": head["ref"], "head_sha": head["sha"], "event": "pull_request_target", "per_page": 100},
    ).json()["workflow_runs"]

    def _matches(item: dict) -> bool:
        if item["head_sha"] != head["sha"] or (item.get("head_branch") and item["head_branch"] != head["ref"]):
            return False
        if prs := item.get("pull_requests"):
            return any(p.get("number") == number for p in prs)
        run_repo = (item.get("head_repository") or {}).get("full_name")
        return not (head_repo and run_repo) or run_repo == head_repo

    if not (run := next((item for item in runs if _matches(item)), None)):
        raise RuntimeError("Could not find the PR-head CLA workflow run")
    if run["conclusion"] not in (None, "success"):
        action.post(f"{GITHUB_API_URL}/repos/{action.repository}/actions/runs/{run['id']}/rerun", hard=True)


def _signed_in_body(body: str) -> bool:
    """Return whether a comment/review body contains the exact CLA signature outside fenced code and HTML comments."""
    cleaned = IGNORED_BODY.sub("\x00", body)
    return any(line.strip(SIGN_STRIP).casefold() == SIGN_TEXT for line in cleaned.splitlines())


def run(action: Action, ledger_action: Action) -> None:
    """Check the PR contributors against the central CLA ledger."""
    number = (action.event_data.get("pull_request") or action.event_data.get("issue"))["number"]
    contributors = _contributors(action, number)
    comments = _comments(action, number)
    content, _ = _ledger(ledger_action)
    signed_ids = {row["id"] for row in content["signedContributors"]}
    contributor_ids = {user["id"] for user in contributors if user["id"] is not None}
    unsigned_ids = contributor_ids - signed_ids
    sources = (
        comments
        + [
            dict(r, created_at=r.get("submitted_at"))
            for r in _paginate(action, f"{GITHUB_API_URL}/repos/{action.repository}/pulls/{number}/reviews")
        ]
        if unsigned_ids
        else comments
    )
    records = {
        comment["user"]["id"]: _record(comment, action, number)
        for comment in sources
        if (comment.get("user") or {}).get("id") in unsigned_ids and _signed_in_body(comment.get("body") or "")
    }
    if records:
        _persist(ledger_action, list(records.values()), action, number)
        signed_ids.update(records)

    signed = [user for user in contributors if user["id"] in signed_ids]
    unsigned = [user for user in contributors if user["id"] is not None and user["id"] not in signed_ids]
    unknown = [user for user in contributors if user["id"] is None]
    if unsigned or unknown or _status_comments(comments):
        _update_comment(action, number, comments, _comment_body(signed, unsigned, unknown))
    if unsigned or unknown:
        raise RuntimeError("All PR contributors must sign the CLA")
    _rerun_pr_check(action, number)


def main() -> None:
    """Run the CLA check from GitHub Actions environment variables."""
    token = os.environ["GITHUB_TOKEN"]
    cla_token = os.environ["CLA_TOKEN"]
    action = Action(token=token)
    run(action, Action(token=cla_token, event_name=action.event_name, event_data=action.event_data))


if __name__ == "__main__":
    main()
