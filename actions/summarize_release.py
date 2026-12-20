# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import os
import re
import subprocess
import time

from .utils import (
    GITHUB_API_URL,
    Action,
    filter_diff_text,
    format_skipped_files_note,
    get_response,
    remove_html_comments,
)

# Environment variables
CURRENT_TAG = os.getenv("CURRENT_TAG")
PREVIOUS_TAG = os.getenv("PREVIOUS_TAG")


def get_release_diff(event, previous_tag: str, latest_tag: str) -> tuple[str, list[str]]:
    """Retrieves the differences between two specified Git tags in a GitHub repository."""
    url = f"{GITHUB_API_URL}/repos/{event.repository}/compare/{previous_tag}...{latest_tag}"
    r = event.get(url, headers=event.headers_diff)
    return filter_diff_text(r.text if r.status_code == 200 else f"Failed to get diff: {r.text}")


def get_prs_between_tags(event, previous_tag: str, latest_tag: str) -> list:
    """Retrieves and processes pull requests merged between two specified tags in a GitHub repository."""
    repo_url = f"{GITHUB_API_URL}/repos/{event.repository}"
    r = event.get(f"{repo_url}/compare/{previous_tag}...{latest_tag}")
    if r.status_code != 200:
        print(f"Failed to get comparison between {previous_tag} and {latest_tag}, status: {r.status_code}")
        return []
    commits = r.json().get("commits")
    if not commits:
        print(f"No commits found in comparison between {previous_tag} and {latest_tag}")
        return []

    order = {commit["sha"]: i for i, commit in enumerate(commits)}
    prs = {}
    for sha in order:
        for pr in event.paginate(f"{repo_url}/commits/{sha}/pulls"):
            if pr.get("merged_at") and pr["merge_commit_sha"] in order:
                prs[pr["number"]] = pr

    # Resolve local references that GitHub's commit associations missed or the token could not read.
    ref = rf"(?:(?<![\w/.-])|(?<![\w.-]){re.escape(event.repository)})#(\d+)"  # "#N" or "owner/repo#N" for this repo
    refs = {int(n) for c in commits for n in re.findall(ref, c["commit"]["message"], flags=re.IGNORECASE)}
    staged = []
    for number in sorted(refs - prs.keys()):
        r = event.get(f"{repo_url}/pulls/{number}")
        if (pr := r.json() if r.status_code == 200 else {}).get("merged_at"):
            if pr["merge_commit_sha"] in order:
                prs[number] = pr
            else:
                # An ancestor of the previous tag has already shipped, even if another PR also contains it.
                url = f"{repo_url}/compare/{previous_tag}...{pr['merge_commit_sha']}"
                r = event.get(url, params={"per_page": 1})
                if r.status_code == 200 and r.json()["status"] in {"ahead", "diverged"}:
                    staged.append(pr)

    # A squash rewrites its commits. Walk verified PRs, including newly found promotions, by their original base and head.
    merged = list(prs.values())
    for outer in merged:
        if not staged:
            break
        if outer["head"]["sha"] not in order:
            url = f"{repo_url}/compare/{outer['base']['sha']}...{outer['head']['sha']}"
            original = {c["sha"] for c in event.paginate(url, key="commits")}
            merged.extend(pr for pr in staged if pr["merge_commit_sha"] in original)
            staged = [pr for pr in staged if pr["merge_commit_sha"] not in original]

    merged.sort(key=lambda p: (p["merged_at"], order.get(p["merge_commit_sha"], -1), p["number"]))
    return [
        {
            "number": pr["number"],
            "title": pr["title"],
            "body": remove_html_comments(pr.get("body") or ""),
            "author": (pr["user"] or {}).get("login", "ghost"),
            "html_url": pr["html_url"],
            "merged_at": pr["merged_at"],
        }
        for pr in merged
    ]


def get_new_contributors(event, prs: list) -> set:
    """Identify new contributors who made their first merged PR in the current release."""
    new_contributors = set()
    checked_authors = set()
    for pr in prs:
        author = pr["author"]
        if author in checked_authors or author == "ghost":
            continue
        checked_authors.add(author)

        time.sleep(2)  # Rate limit: GitHub search API has strict limits
        merged_at = pr.get("merged_at")
        base_q = f"repo:{event.repository}+author:{author}+is:pr+is:merged"
        url = (
            f"{GITHUB_API_URL}/search/issues?q={base_q}+merged:<{merged_at}&per_page=1"
            if merged_at
            else f"{GITHUB_API_URL}/search/issues?q={base_q}&sort=created&order=asc&per_page=1"
        )
        r = event.get(url)
        if r.status_code == 200:
            data = r.json()
            if not data.get("incomplete_results") and (
                data.get("total_count") == 0
                if merged_at
                else bool(data.get("items")) and data["items"][0]["number"] == pr["number"]
            ):
                new_contributors.add(author)
        elif r.status_code in {403, 429}:
            print(f"⚠️ Rate limit hit checking {author}, stopping contributor check")
            break
        else:
            print(f"Failed to check {author}: {r.status_code}")
    return new_contributors


def generate_release_summary(
    event,
    diff: tuple[str, list[str]],
    prs: list,
    latest_tag: str,
    previous_tag: str,
) -> str:
    """Generate a concise release summary with key changes, purpose, and impact for a new Ultralytics version."""
    diff_text, skipped_files = diff
    pr_summaries = "\n\n".join(
        [f"PR #{pr['number']}: {pr['title']} by @{pr['author']}\n{pr['body'][:1000]}" for pr in prs]
    )

    current_pr = prs[-1] if prs else None
    current_pr_summary = (
        f"Current PR #{current_pr['number']}: {current_pr['title']} by @{current_pr['author']}\n{current_pr['body'][:1000]}"
        if current_pr
        else "No current PR found."
    )

    whats_changed = "\n".join([f"* {pr['title']} by @{pr['author']} in {pr['html_url']}" for pr in prs])

    # Generate New Contributors section
    new_contributors = get_new_contributors(event, prs)
    new_contributors_section = (
        "\n## New Contributors\n"
        + "\n".join(
            [
                f"* @{contributor} made their first contribution in {next(pr['html_url'] for pr in prs if pr['author'] == contributor)}"
                for contributor in new_contributors
            ]
        )
        if new_contributors
        else ""
    )

    full_changelog = f"https://github.com/{event.repository}/compare/{previous_tag}...{latest_tag}"
    release_suffix = (
        f"\n\n## What's Changed\n{whats_changed}\n{new_contributors_section}\n\n**Full Changelog**: {full_changelog}\n"
    )

    messages = [
        {
            "role": "system",
            "content": "You are an Ultralytics AI assistant skilled in software development and technical communication. Your task is to summarize GitHub releases in a way that is detailed, accurate, and understandable to both expert developers and non-expert users. Focus on highlighting the key changes and their impact in simple and intuitive terms.",
        },
        {
            "role": "user",
            "content": f"Summarize the updates made in the '{latest_tag}' tag, focusing on major model or features changes, their purpose, and potential impact. Keep the summary clear and suitable for a broad audience. Add emojis to enliven the summary. Prioritize changes from the current PR (the last in the list), which is usually the most important in the release. Reply directly with a summary along these example guidelines, though feel free to adjust as appropriate:\n\n"
            f"## 🌟 Summary (single-line synopsis)\n"
            f"## 📊 Key Changes (bullet points highlighting any major changes)\n"
            f"## 🎯 Purpose & Impact (bullet points explaining any benefits and potential impact to users)\n\n\n"
            f"Here's the information about the current PR:\n\n{current_pr_summary}\n\n"
            f"Here's the information about PRs merged between the previous release and this one:\n\n{pr_summaries[:30000]}\n\n"
            f"Here's the release diff:\n\n{diff_text[:300000]}{format_skipped_files_note(skipped_files)}",
        },
    ]
    return get_response(messages) + release_suffix


def create_github_release(event, tag_name: str, name: str, body: str):
    """Create a GitHub release, retrying server errors and raising when the release still does not exist."""
    url = f"{GITHUB_API_URL}/repos/{event.repository}/releases"
    data = {"tag_name": tag_name, "name": name, "body": body, "draft": False, "prerelease": False}
    for attempt in range(3):  # GitHub rejects a second release for one tag, so retrying a 5xx POST cannot duplicate it
        status = event.post(url, json=data).status_code
        if status < 500 or attempt == 2:
            break
        time.sleep(30 * (attempt + 1))
    if status != 201:  # a 5xx may still have created the release, turning the retry into a 422 duplicate
        event.get(f"{url}/tags/{tag_name}", hard=True)


def _git(*args: str) -> str:
    """Run a git command and return stdout."""
    return subprocess.run(["git", *args], check=True, text=True, capture_output=True).stdout


def get_actual_previous_tag(current_tag: str) -> str:
    """Gets the actual previous tag or commit SHA using git, excluding the current tag."""
    try:
        return _git("describe", "--tags", "--abbrev=0", "--exclude", current_tag).strip()
    except subprocess.CalledProcessError:
        try:
            first = _git("rev-list", "--max-parents=0", "HEAD").split()[0]
            if (
                first == _git("rev-parse", "HEAD").strip()
                and _git("rev-parse", "--is-shallow-repository").strip() == "true"
            ):
                fallback = f"{current_tag}~1" if current_tag else "HEAD~1"
                print(f"Shallow depth-1 clone has no previous tag, using {fallback}")
                return fallback
            print(f"No previous tag found. Using first commit: {first[:7]}")
            return first
        except (subprocess.CalledProcessError, IndexError):
            print("Warning: Could not determine first commit, using HEAD~1")
            return "HEAD~1"


def main(*args, **kwargs):
    """Automates generating and publishing a GitHub release summary from PRs and commit differences."""
    event = Action(*args, **kwargs)

    if not all([event.token, CURRENT_TAG]):
        raise ValueError("One or more required environment variables are missing.")

    # Try PREVIOUS_TAG first, fall back to actual previous tag if comparison fails
    previous_tag = PREVIOUS_TAG or get_actual_previous_tag(CURRENT_TAG)

    # Test if the previous tag works for comparison
    test_url = f"{GITHUB_API_URL}/repos/{event.repository}/compare/{previous_tag}...{CURRENT_TAG}"
    if event.get(test_url).status_code != 200:
        previous_tag = get_actual_previous_tag(CURRENT_TAG)
        print(f"Using actual previous tag: {previous_tag}")

    # Get the diff between the tags
    diff = get_release_diff(event, previous_tag, CURRENT_TAG)

    # Get PRs merged between the tags; a release without its PR list beats a failed release
    try:
        prs = get_prs_between_tags(event, previous_tag, CURRENT_TAG)
    except Exception as e:
        print(f"Failed to list PRs: {e}")
        prs = []

    # Generate release summary
    try:
        summary = generate_release_summary(event, diff, prs, CURRENT_TAG, previous_tag)
    except Exception as e:
        print(f"Failed to generate summary: {e}")
        summary = "Failed to generate summary."

    commit_message = _git("log", "-1", "--pretty=%B").split("\n")[0].strip()
    create_github_release(event, CURRENT_TAG, f"{CURRENT_TAG} - {commit_message}", summary)


if __name__ == "__main__":
    main()
