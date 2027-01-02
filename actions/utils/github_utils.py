# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import time
from itertools import count
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from actions import __version__
from actions.utils.common_utils import filter_diff_text, parse_diff_path, should_skip_file, split_pr_summary

GITHUB_API_URL = "https://api.github.com"
GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"

# GraphQL Queries
GRAPHQL_PR_CONTRIBUTORS = (
    "query($owner: String!, $repo: String!, $pr_number: Int!) { repository(owner: $owner, name: $repo) { "
    "pullRequest(number: $pr_number) { closingIssuesReferences(first: 50) { nodes { number repository { nameWithOwner } } } "
    "url title author { login, __typename } reviews(first: 50) { nodes { author { login, __typename } } } "
    "comments(first: 50) { nodes { author { login, __typename } } } commits(first: 100) { totalCount nodes { "
    "commit { message author { email user { login } } committer { email user { login } } } } } } } }"
)

GRAPHQL_UPDATE_DISCUSSION = "mutation($discussionId: ID!, $title: String!, $body: String!) { updateDiscussion(input: {discussionId: $discussionId, title: $title, body: $body}) { discussion { id } } }"
GRAPHQL_CLOSE_DISCUSSION = (
    "mutation($discussionId: ID!) { closeDiscussion(input: {discussionId: $discussionId}) { discussion { id } } }"
)
GRAPHQL_LOCK_DISCUSSION = "mutation($lockableId: ID!) { lockLockable(input: {lockableId: $lockableId}) { lockedRecord { ... on Discussion { id } } } }"
GRAPHQL_ADD_DISCUSSION_COMMENT = "mutation($discussionId: ID!, $body: String!) { addDiscussionComment(input: {discussionId: $discussionId, body: $body}) { comment { id } } }"
GRAPHQL_ADD_LABELS_TO_DISCUSSION = "mutation($labelableId: ID!, $labelIds: [ID!]!) { addLabelsToLabelable(input: {labelableId: $labelableId, labelIds: $labelIds}) { labelable { ... on Discussion { id } } } }"


class Action:
    """Handles GitHub Actions API interactions and event processing."""

    TRANSIENT_STATUS = (429, 500, 502, 503, 504)

    def __init__(
        self,
        token: str | None = None,
        event_name: str | None = None,
        event_data: dict | None = None,
        verbose: bool = True,
    ):
        """Initializes a GitHub Actions API handler with token and event data for processing events."""
        self.token = token or os.getenv("GITHUB_TOKEN")
        self.event_name = event_name or os.getenv("GITHUB_EVENT_NAME")
        self.event_data = (
            event_data if event_data is not None else self._load_event_data(os.getenv("GITHUB_EVENT_PATH"))
        )
        self.pr = self.event_data.get("pull_request", {})
        self.repository = self.event_data.get("repository", {}).get("full_name")
        self.owner, self.repo_name = self.repository.split("/") if self.repository else (None, None)
        self.headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json"}
        self.headers_diff = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github.v3.diff"}
        self.session = requests.Session()
        self.session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))  # thread-safe Bearer
        # Retry transient GitHub failures: connection errors for every method, 429/5xx only for idempotent methods so a
        # retried POST can never double-post; the final response still flows through the status checks below. Waits of
        # 0, 4, 8, 16 and 32 s outlast the brief GitHub 5xx bursts that crashed run-once fork-PR tasks after 3 retries
        retry = Retry(
            total=5,
            backoff_factor=2,
            status_forcelist=self.TRANSIENT_STATUS,
            allowed_methods=["GET", "PUT", "DELETE"],
            raise_on_status=False,
        )
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.verbose = verbose
        self.eyes_reaction_id = None
        self._pr_diff_cache = None
        self._added_files = None
        self._diff_incomplete = False
        self._username_cache = None
        self._default_status = {
            "get": [200, 204],
            "post": [200, 201, 204],
            "put": [200, 201, 204],
            "patch": [200],
            "delete": [200, 204],
        }

    def _request(
        self, method: str, url: str, headers=None, expected_status=None, hard=False, retry_statuses=(), **kwargs
    ):
        """Unified request handler with error checking and optional caller-specific status retries."""
        kwargs.setdefault("timeout", (10, 60))
        for attempt in range(4 if retry_statuses else 1):
            r = getattr(self.session, method)(url, headers=headers or self.headers, **kwargs)
            if r.status_code not in retry_statuses or attempt == 3:
                break
            try:
                delay = float(r.headers["Retry-After"])
            except (KeyError, TypeError, ValueError):
                delay = float(2 ** (attempt + 1))
            time.sleep(delay)
        expected = expected_status or self._default_status[method]
        status_expected = r.status_code in expected

        if self.verbose:
            elapsed = r.elapsed.total_seconds()
            icon, label = ("ℹ", "Response") if status_expected else ("✗", "❌ Error")
            success = status_expected and r.status_code < 400
            print(f"{'✓' if success else icon} {method.upper()} {url} → {r.status_code} ({elapsed:.1f}s)", flush=True)
            if not success:
                try:
                    error_data = r.json()
                    print(f"  {label}: {error_data.get('message', 'No message')}")
                    if errors := error_data.get("errors"):
                        print(f"  Details: {errors}")
                except Exception:
                    print(f"  {label}: {r.text[:1000]}")

        if not status_expected and hard:
            r.raise_for_status()
        return r

    def get(self, url, **kwargs):
        """Performs GET request with error handling."""
        return self._request("get", url, **kwargs)

    def paginate(self, url, params=None, key=None, **kwargs) -> list:
        """Collect REST pages, reading wrapped arrays from `key` and keeping completed pages on soft HTTP errors."""
        items = []
        for page in count(1):
            response = self.get(url, params={**(params or {}), "per_page": 100, "page": page}, **kwargs)
            if response.status_code != 200:
                return [] if kwargs.get("hard") else items
            data = response.json()
            page_items = data[key] if (key and kwargs.get("hard")) else (data.get(key) or []) if key else data
            items.extend(page_items)
            if len(items) > 10_000:
                raise RuntimeError(f"GitHub collection exceeded 10,000 items: {url}")
            if len(page_items) < 100:
                return items

    def post(self, url, **kwargs):
        """Performs POST request with error handling."""
        return self._request("post", url, **kwargs)

    def put(self, url, **kwargs):
        """Performs PUT request with error handling."""
        return self._request("put", url, **kwargs)

    def patch(self, url, **kwargs):
        """Performs PATCH request with error handling."""
        return self._request("patch", url, **kwargs)

    def delete(self, url, **kwargs):
        """Performs DELETE request with error handling."""
        return self._request("delete", url, **kwargs)

    @staticmethod
    def _load_event_data(event_path: str) -> dict:
        """Load GitHub event data from path if it exists."""
        return json.loads(Path(event_path).read_text()) if event_path and Path(event_path).exists() else {}

    def is_repo_private(self) -> bool:
        """Checks if the repository is private using event data."""
        return self.event_data.get("repository", {}).get("private", False)

    def get_username(self) -> str | None:
        """Gets username associated with the GitHub token with caching."""
        if self._username_cache:
            return self._username_cache

        result = self.graphql_request("query { viewer { login } }")
        self._username_cache = ((result.get("data") or {}).get("viewer") or {}).get("login")
        return self._username_cache

    def is_org_member(self, username: str, live: bool = False) -> bool:
        """Checks if a user is a member of the organization."""
        if not live and any(
            ((item := self.event_data.get(k) or {}).get("user") or {}).get("login") == username
            and item.get("author_association") in {"OWNER", "MEMBER"}
            for k in ("comment", "issue", "pull_request", "discussion")
        ):
            return True
        url = f"{GITHUB_API_URL}/orgs/{self.owner}/members/{username}"
        return self.get(url, expected_status=[204, 404]).status_code == 204

    def should_skip_pr_author(self) -> bool:
        """Checks if PR should be skipped based on author (self-authored or bot PRs)."""
        if not self.pr:
            return False
        user = self.pr.get("user") or {}
        if pr_author := user.get("login"):
            if pr_author == self.get_username():
                print(f"Skipping: PR author ({pr_author}) is the same as bot")
                return True
            # Check both user.type and [bot] suffix for robust bot detection
            if user.get("type") == "Bot" or pr_author.endswith("[bot]"):
                print(f"Skipping: PR author ({pr_author}) is a bot")
                return True
        return False

    def should_skip_llm(self) -> bool:
        """Check if LLM operations should be skipped (no API key found)."""
        from actions.utils.openai_utils import ANTHROPIC_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY

        if not OPENAI_API_KEY and not ANTHROPIC_API_KEY and not GEMINI_API_KEY:
            print("⚠️ Skipping LLM operations (no OPENAI_API_KEY, ANTHROPIC_API_KEY, or GEMINI_API_KEY found)")
            return True
        return False

    def get_compare_diff(self, base: str, head: str, keep: set[str] | None = None) -> tuple[str, list[str]]:
        """Retrieve the filtered diff between two tags or commits, optionally of the files in `keep` only."""
        r = self.get(f"{GITHUB_API_URL}/repos/{self.repository}/compare/{base}...{head}", headers=self.headers_diff)
        return filter_diff_text(r.text if r.status_code == 200 else f"Failed to get diff: {r.text}", keep=keep)

    def get_pr_diff(self) -> tuple[str, list[str]]:
        """Retrieve the live PR once and cache its diff pinned to immutable base and head commits."""
        if self._pr_diff_cache:
            return self._pr_diff_cache

        original_head = (self.pr.get("head") or {}).get("sha")
        self.pr = self.get(f"{GITHUB_API_URL}/repos/{self.repository}/pulls/{self.pr['number']}", hard=True).json()
        # Only substitute this run's auto-format commit if no newer commit has landed on the PR since
        if (pushed_sha := os.getenv("AUTO_FORMAT_SHA")) and (
            not original_head or self.pr["head"]["sha"] == original_head
        ):
            self.pr["head"]["sha"] = pushed_sha
        repo, base, head = f"{GITHUB_API_URL}/repos/{self.repository}", self.pr["base"]["sha"], self.pr["head"]["sha"]
        url = f"{repo}/compare/{base}...{head}"
        # A head just pushed to a fork can briefly 404 on the base repo while propagating asynchronously
        response = self.get(url, headers=self.headers_diff, retry_statuses=(404,))
        # The App formats every file when a PR opens: keep those that people changed between its commits. Only its status
        # proves who made a commit, since anyone can copy the message to hide code from the review
        compare = self.get(url)
        data, keep, start, spans = compare.json() if compare.status_code == 200 else {}, None, base, []
        for commit in data.get("commits") or []:
            sha = commit["sha"]
            if commit["commit"]["message"].startswith("Auto-format by ") and any(
                s["description"] == "In progress (formatted)" for s in self.paginate(f"{repo}/commits/{sha}/statuses")
            ):
                spans.append(f"{start}...{commit['parents'][0]['sha']}")
                start = sha
            elif spans and len(commit["parents"]) > 1:  # a merge can undo what the base branch changed
                spans += [f"{start}...{parent['sha']}" for parent in commit["parents"]]
        if spans and len(data["commits"]) < 250:  # GitHub lists at most 250
            replies = [self.get(f"{repo}/compare/{span}") for span in (*spans, f"{start}...{head}")]
            files = [r.json().get("files") if r.status_code == 200 else None for r in replies]
            if all(f is not None and len(f) < 300 for f in files):  # GitHub lists at most 300
                keep = {f.get(k) for span in files for f in span for k in ("filename", "previous_filename")}
        if response.status_code == 200:
            diff = response.text or "ERROR: EMPTY DIFF, NO CODE CHANGES IN THIS PR."
            added: set[str] = set()
            self._pr_diff_cache = filter_diff_text(diff, added, keep)
            self._added_files = sorted(added)
            self._diff_incomplete = False
            return self._pr_diff_cache
        if response.status_code == 406:
            # Lockfile-bloated PRs exceed GitHub's 20,000-line raw diff cap; rebuild from pinned compare JSON patches
            files = data.get("files")
            if keep is not None:
                if len(files) >= 300:  # GitHub lists at most 300 here and 3000 there
                    files = self.paginate(f"{repo}/pulls/{self.pr['number']}/files", hard=True)
                    if len(files) >= 3000 or self.get_pr_head_sha() != head:  # cut off, or a newer commit's
                        files = None
                files = files and [f for f in files if f["filename"] in keep]
            if files is not None and (files or keep is not None) and len(files) < 300:
                chunks, skipped, added_list = [], [], []
                for f in files:
                    if not (name := f.get("filename")):
                        continue
                    status = f.get("status")
                    if status in {"added", "copied"}:
                        added_list.append(name)
                    if should_skip_file(name):
                        skipped.append(name)
                        continue
                    patch = f.get("patch")
                    patch_lines = patch.split("\n") if patch else []
                    complete = (
                        isinstance(f.get("additions"), int)
                        and isinstance(f.get("deletions"), int)
                        and sum(line.startswith("+") for line in patch_lines) == f["additions"]
                        and sum(line.startswith("-") for line in patch_lines) == f["deletions"]
                        if patch
                        else f.get("changes") == 0
                    )
                    header = f"diff --git a/{name} b/{name}"
                    prev = f.get("previous_filename") or name
                    if not complete or any(c in name + prev for c in "\r\n") or parse_diff_path(header) != name:
                        break  # omitted, truncated, or unrepresentable path: fail closed
                    headers = [header]
                    if status in {"renamed", "copied"} and prev != name:
                        headers.append(f"# {status} from {prev}")
                    elif status and status != "modified":
                        headers.append(f"# {status} file")
                    if patch:
                        headers.append(patch)
                    elif not status or status == "modified":
                        headers.append(f"# status: {status or 'unknown'} (mode/binary change; raw diff unavailable)")
                    chunks.append("\n".join(headers))
                else:
                    if chunks or skipped or not files:
                        self._added_files = sorted(set(added_list))
                        self._diff_incomplete = (
                            True  # compare JSON omits file modes (symlinks/exec bits); block auto-approve
                        )
                        self._pr_diff_cache = ("\n".join(chunks), sorted(set(skipped)))
                        return self._pr_diff_cache
            diff = "ERROR: PR diff exceeds GitHub's 20,000 line limit, unable to retrieve diff."
        else:
            diff = "ERROR: UNABLE TO RETRIEVE DIFF."
        self._added_files = []
        self._diff_incomplete = False
        self._pr_diff_cache = filter_diff_text(diff)
        return self._pr_diff_cache

    def get_pr_head_sha(self) -> str | None:
        """Return the live PR head SHA."""
        if not self.pr:
            return None
        response = self.get(f"{GITHUB_API_URL}/repos/{self.repository}/pulls/{self.pr.get('number')}")
        if response.status_code == 200 and (sha := (response.json().get("head") or {}).get("sha")):
            return sha
        return None

    def get_repo_data(self, endpoint: str) -> dict:
        """Fetches repository data from a specified endpoint."""
        return self.get(f"{GITHUB_API_URL}/repos/{self.repository}/{endpoint}", hard=True).json()

    def toggle_eyes_reaction(self, add: bool = True) -> None:
        """Adds or removes eyes emoji reaction."""
        if self.event_name in ["pull_request", "pull_request_target"]:
            id = self.pr.get("number")
        elif self.event_name == "issue_comment":
            id = f"comments/{self.event_data.get('comment', {}).get('id')}"
        else:
            id = self.event_data.get("issue", {}).get("number")
        if not id:
            return

        url = f"{GITHUB_API_URL}/repos/{self.repository}/issues/{id}/reactions"
        if add:
            response = self.post(url, json={"content": "eyes"})
            if response.status_code == 201:
                self.eyes_reaction_id = response.json().get("id")
        elif self.eyes_reaction_id:
            self.delete(f"{url}/{self.eyes_reaction_id}")
            self.eyes_reaction_id = None

    def graphql_request(self, query: str, variables: dict | None = None) -> dict:
        """Executes a GraphQL query against the GitHub API."""
        response = self.post(GITHUB_GRAPHQL_URL, json={"query": query, "variables": variables})
        result = response.json() if response.status_code == 200 else {"errors": [f"HTTP {response.status_code}"]}
        if "data" not in result or result.get("errors"):
            print(result.get("errors"))
        return result

    def update_pr_description(
        self, number: int, new_summary: str, max_retries: int = 2, fallback_description: str = ""
    ):
        """Update a PR description with a summary while preserving its current body."""
        url = f"{GITHUB_API_URL}/repos/{self.repository}/pulls/{number}"
        description = self.get(url, hard=True).json().get("body") or ""
        for _ in range(max_retries if not description and not fallback_description else 0):
            time.sleep(1)
            description = self.get(url, hard=True).json().get("body") or ""
            if description:
                break
        description = description or fallback_description

        description = split_pr_summary(description)[0].rstrip()  # replaces only the App's own trailing summary
        self.patch(url, json={"body": f"{description}\n\n{new_summary}" if description else new_summary})

    def get_label_ids(self, labels: list[str], repo_labels: list[dict] | None = None) -> list[str]:
        """Retrieves GitHub label node IDs for label names from `repo_labels` or paginated REST labels."""
        all_labels = (
            self.paginate(f"{GITHUB_API_URL}/repos/{self.repository}/labels") if repo_labels is None else repo_labels
        )
        label_map = {label["name"].lower(): label["node_id"] for label in all_labels if label.get("node_id")}
        return [label_map[label.lower()] for label in labels if label.lower() in label_map]

    def apply_labels(
        self, number: int, node_id: str, labels: list[str], issue_type: str, repo_labels: list[dict] | None = None
    ):
        """Applies specified labels to a GitHub issue, pull request, or discussion."""
        if issue_type == "discussion":
            label_ids = self.get_label_ids(labels, repo_labels)
            if not label_ids:
                print("No valid labels to apply.")
                return
            self.graphql_request(GRAPHQL_ADD_LABELS_TO_DISCUSSION, {"labelableId": node_id, "labelIds": label_ids})
        else:
            url = f"{GITHUB_API_URL}/repos/{self.repository}/issues/{number}/labels"
            self.post(url, json={"labels": labels})

    def remove_labels(self, number: int, labels: tuple[str, ...]):
        """Removes specified labels from an issue or PR."""
        for label in labels:
            self.delete(f"{GITHUB_API_URL}/repos/{self.repository}/issues/{number}/labels/{label}")

    def add_comment(self, number: int, node_id: str, comment: str, issue_type: str):
        """Adds a comment to an issue, pull request, or discussion."""
        if issue_type == "discussion":
            self.graphql_request(GRAPHQL_ADD_DISCUSSION_COMMENT, variables={"discussionId": node_id, "body": comment})
        else:
            self.post(f"{GITHUB_API_URL}/repos/{self.repository}/issues/{number}/comments", json={"body": comment})

    def update_content(
        self, number: int, node_id: str, issue_type: str, title: str | None = None, body: str | None = None
    ):
        """Updates the title and/or body of an issue, pull request, or discussion."""
        fields = {k: v for k, v in (("title", title), ("body", body)) if v}
        if issue_type == "discussion":
            self.graphql_request(GRAPHQL_UPDATE_DISCUSSION, variables={"discussionId": node_id, **fields})
        else:
            self.patch(f"{GITHUB_API_URL}/repos/{self.repository}/issues/{number}", json=fields)

    def close_item(self, number: int, node_id: str, issue_type: str):
        """Closes an issue, pull request, or discussion."""
        if issue_type == "discussion":
            self.graphql_request(GRAPHQL_CLOSE_DISCUSSION, variables={"discussionId": node_id})
        else:
            url = f"{GITHUB_API_URL}/repos/{self.repository}/issues/{number}"
            self.patch(url, json={"state": "closed"})

    def lock_item(self, number: int, node_id: str, issue_type: str):
        """Locks an issue, pull request, or discussion to prevent further interactions."""
        if issue_type == "discussion":
            self.graphql_request(GRAPHQL_LOCK_DISCUSSION, variables={"lockableId": node_id})  # a reason is rejected
        else:
            url = f"{GITHUB_API_URL}/repos/{self.repository}/issues/{number}/lock"
            self.put(url, json={"lock_reason": "off-topic"})

    def block_user(self, username: str):
        """Blocks a user from the organization."""
        self.put(f"{GITHUB_API_URL}/orgs/{self.owner}/blocks/{username}")

    def handle_alert(self, number: int, node_id: str, issue_type: str, username: str, block: bool = False):
        """Handles content flagged as alert: updates content, locks, optionally closes and blocks user."""
        new_title = "Content Under Review"
        new_body = """This post has been flagged for review by [Ultralytics Actions](https://www.ultralytics.com/actions) due to possible spam, abuse, or off-topic content. For more information please see our:

- [Code of Conduct](https://docs.ultralytics.com/help/code-of-conduct)
- [Security Policy](https://docs.ultralytics.com/help/security)

For questions or bug reports related to this action please visit https://github.com/ultralytics/actions.

Thank you 🙏
"""
        self.update_content(number, node_id, issue_type, title=new_title, body=new_body)
        if issue_type != "pull request":
            self.close_item(number, node_id, issue_type)
        self.lock_item(number, node_id, issue_type)
        if block:
            self.block_user(username)

    def get_pr_contributors(self) -> tuple[str | None, dict]:
        """Gets PR contributors and closing issues, returns (pr_credit_string, pr_data)."""
        variables = {"owner": self.owner, "repo": self.repo_name, "pr_number": self.pr["number"]}
        result = self.graphql_request(GRAPHQL_PR_CONTRIBUTORS, variables=variables)
        data = ((result.get("data") or {}).get("repository") or {}).get("pullRequest")
        if not data:
            return None, {}

        try:
            comments = (data["reviews"] or {}).get("nodes", []) + (data["comments"] or {}).get("nodes", [])
            username = self.get_username()
            pr_author = data.get("author")
            author = pr_author["login"] if pr_author and pr_author.get("__typename") != "Bot" else None

            contributors = {
                x["author"]["login"]
                for x in comments
                if x and x.get("author") and x["author"].get("__typename") != "Bot"
            }

            commits = data["commits"] or {"totalCount": 0, "nodes": []}
            if commits["totalCount"] <= len(commits["nodes"]):  # past one page (a repository sync) it is a partial list
                for commit in commits["nodes"]:
                    ref = re.search(r"\(#(\d+)\)$", commit["commit"]["message"].split("\n")[0])
                    # Another PR's squash commit replayed from the base, judged by its headline alone: a co-author
                    # commit whose headline ends citing another number is skipped too
                    if ref and int(ref[1]) != self.pr["number"]:
                        continue
                    for user_type in ["author", "committer"]:
                        # A commit's user is always typed User, so a bot shows only as its "[bot]" login, and a
                        # tool's shared noreply@ address (an AI agent's commit identity) maps to whichever account
                        # claimed it
                        git_user = commit["commit"].get(user_type) or {}
                        if (
                            (user := git_user.get("user"))
                            and not user["login"].endswith("[bot]")
                            and not (git_user.get("email") or "").startswith("noreply@")
                        ):
                            contributors.add(user["login"])

            contributors.discard(author)
            contributors.discard(username)

            pr_credit = ""
            if author and author != username:
                pr_credit += f"@{author}"
            if contributors:
                pr_credit += (" with contributions from " if pr_credit else "") + ", ".join(
                    f"@{c}" for c in sorted(contributors)
                )

            return pr_credit, data
        except (KeyError, TypeError) as e:
            print(f"Error parsing GraphQL response: {e}")
            return None, {}

    def print_info(self):
        """Print GitHub Actions information including event details and repository information."""
        head = self.pr.get("head") or {}
        info = {
            "github.event_name": self.event_name,
            "github.event.action": self.event_data.get("action"),
            "github.repository": self.repository,
            "github.repository.private": self.is_repo_private(),
            "github.event.pull_request.number": self.pr.get("number"),
            "github.event.pull_request.head.repo.full_name": (head.get("repo") or {}).get("full_name"),
            "github.actor": os.getenv("GITHUB_ACTOR"),
            "github.event.pull_request.head.ref": head.get("ref"),
            "github.ref": os.getenv("GITHUB_REF"),
            "github.head_ref": os.getenv("GITHUB_HEAD_REF"),
            "github.base_ref": os.getenv("GITHUB_BASE_REF"),
            "github.base_sha": (self.pr.get("base") or {}).get("sha"),
        }

        if self.event_name == "discussion":
            discussion = self.event_data.get("discussion", {})
            info.update(
                {
                    "github.event.discussion.node_id": discussion.get("node_id"),
                    "github.event.discussion.number": discussion.get("number"),
                }
            )

        width = max(len(k) for k in info) + 5
        header = f"Ultralytics Actions {__version__} Information " + "-" * 40
        print(f"{header}\n" + "\n".join(f"{k:<{width}}{v}" for k, v in info.items()) + f"\n{'-' * len(header)}")


def ultralytics_actions_info():
    """Return GitHub Actions environment information and configuration details for Ultralytics workflows."""
    Action().print_info()
