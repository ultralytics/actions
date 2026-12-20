# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license
"""Update GitHub Actions versions across organization repositories with cached version resolution."""

import os
import re

from actions.utils import Action

# Matches: `uses: owner/repo@ref` or `uses: owner/repo/path@ref` with optional `# comment` (handles LF and CRLF)
USES_PATTERN = re.compile(
    r"^(?P<indent>[ \t]*-?[ \t]*uses:[ \t]*)(?P<action>[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._/-]*)?)@(?P<ref>[^\s#]+?)(?P<comment>[ \t]+#[^\r\n]*)?[ \t]*(?=\r?$)",
    re.MULTILINE,
)


def is_sha(ref):
    """Check if a reference is a full SHA (40 hex chars)."""
    return bool(re.fullmatch(r"[0-9a-f]{40}", ref))


def is_branch(ref):
    """Check if a reference is likely a branch name (not a version tag or SHA)."""
    return not is_sha(ref) and not re.match(r"^v?\d", ref) and "release" not in ref


def is_stable_patch(ref):
    """Check if a ref is a stable major.minor.patch version tag."""
    return bool(re.fullmatch(r"v?\d+\.\d+\.\d+", ref))


def parse_version(ref):
    """Parse a stable major.minor.patch ref into a comparable version tuple."""
    if not is_stable_patch(ref):
        return None
    return tuple(int(x) for x in ref.lstrip("v").split("."))


def is_newer_version(current_ref, latest_ref):
    """Check if latest_ref is semantically newer than current_ref."""
    current = parse_version(current_ref)
    latest = parse_version(latest_ref)
    if not current or not latest:
        return False
    return latest > current


def ref_version(ref, comment=""):
    """Get the version label to show in titles."""
    if is_sha(ref):
        tag = comment.lstrip().lstrip("#").strip()
        if re.match(r"^v?\d", tag):
            return tag
    return ref


def get_latest_release(action, client, cache):
    """Get latest release tag and its commit SHA for an action, using cache."""
    repo = "/".join(action.split("/")[:2])
    if repo in cache:
        return cache[repo]

    r = client.get(f"https://api.github.com/repos/{repo}/releases/latest")
    if r.status_code != 200:
        print(f"  Could not resolve latest version for {repo}")
        cache[repo] = None
        return None

    tag = r.json().get("tag_name", "")
    if not tag or not is_stable_patch(tag):
        cache[repo] = None
        return None

    # Resolve tag to commit SHA (handles annotated tags)
    sha = None
    r2 = client.get(f"https://api.github.com/repos/{repo}/git/ref/tags/{tag}")
    if r2.status_code == 200:
        obj = r2.json().get("object", {})
        if obj.get("type") == "tag":
            r3 = client.get(obj["url"])
            sha = r3.json().get("object", {}).get("sha") if r3.status_code == 200 else None
        else:
            sha = obj.get("sha")

    # Check if the major-only tag exists (e.g., 'v8' for release 'v8.0.0')
    major_match = re.match(r"^(v?)(\d+)", tag)
    major_tag = f"{major_match.group(1)}{major_match.group(2)}" if major_match else None
    has_major_tag = False
    if major_tag and major_tag != tag:
        r3 = client.get(f"https://api.github.com/repos/{repo}/git/ref/tags/{major_tag}")
        has_major_tag = r3.status_code == 200

    cache[repo] = {"tag": tag, "sha": sha, "major_tag": major_tag if major_tag == tag or has_major_tag else None}
    print(f"  Cached {repo}: {tag} ({sha[:8]})" if sha else f"  Cached {repo}: {tag}")
    return cache[repo]


def compute_update(current_ref, comment, latest):
    """Determine the updated ref and comment for an action line.

    Returns (new_ref, new_comment) or None if no update needed.
    """
    if not latest:
        return None

    latest_tag = latest["tag"]
    latest_sha = latest["sha"]

    if is_sha(current_ref):
        if not latest_sha or current_ref == latest_sha:
            return None
        # Never downgrade a SHA pin when an older-major maintenance release becomes /releases/latest
        current_tag = ref_version(current_ref, comment)
        if parse_version(current_tag) and not is_newer_version(current_tag, latest_tag):
            return None
        return latest_sha, f" # {latest_tag}"

    # Tag reference: check if there's a newer version
    current_major = re.match(r"^v?(\d+)", current_ref)
    latest_major = re.match(r"^v?(\d+)", latest_tag)
    if not current_major or not latest_major:
        return None

    if re.fullmatch(r"v?\d+", current_ref):
        # Major-only tag like @v6 -> update to @v8 only if that tag actually exists.
        if int(latest_major.group(1)) > int(current_major.group(1)) and latest.get("major_tag"):
            return latest["major_tag"], comment
    # Specific tag like @v2.8.0 -> update to the latest tag only when it is semantically newer.
    elif current_ref != latest_tag and is_newer_version(current_ref, latest_tag):
        return latest_tag, comment

    return None


def get_workflow_files(org, repo, client):
    """Fetch workflow file paths and action.yml from a repo using the GitHub API."""
    files = []

    r = client.get(f"https://api.github.com/repos/{org}/{repo}/contents/.github/workflows")
    if r.status_code == 200:
        files.extend(
            f["path"] for f in r.json() if isinstance(f, dict) and f.get("name", "").endswith((".yml", ".yaml"))
        )

    for name in ("action.yml", "action.yaml"):
        r = client.get(f"https://api.github.com/repos/{org}/{repo}/contents/{name}")
        if r.status_code == 200:
            files.append(name)

    return files


def get_file_content(org, repo, path, client):
    """Fetch raw file content from a repo."""
    headers = {**client.headers, "Accept": "application/vnd.github.v3.raw"}
    r = client.get(f"https://api.github.com/repos/{org}/{repo}/contents/{path}", headers=headers)
    return r.text if r.status_code == 200 else None


def make_pr_title(action, new_ref, new_comment="", old_versions=None):
    """Generate a Dependabot-style PR title for an action update."""
    new_ver = ref_version(new_ref, new_comment)
    if old_versions:
        if len(old_versions) == 1:
            old_ver = next(iter(old_versions))
            return f"Bump {action} from {old_ver} to {new_ver} in /.github/workflows"
        return f"Bump {action} from various versions to {new_ver} in /.github/workflows"
    return f"Bump {action} to {new_ver} in /.github/workflows"


def title_exists(open_titles, action, new_ref, new_comment, old_versions):
    """Check if an equivalent PR title is already open."""
    new_ver = re.escape(ref_version(new_ref, new_comment))
    action = re.escape(action)
    pattern = re.compile(rf"^Bump {action} (?:to|from .+ to) {new_ver} in /\.github/workflows$")
    return any(pattern.fullmatch(title) for title in open_titles)


def get_open_pr_titles(org, repo, client):
    """Get titles of all open PRs in a repo."""
    prs = client.paginate(f"https://api.github.com/repos/{org}/{repo}/pulls", params={"state": "open"}, hard=True)
    return {pr["title"] for pr in prs}


def _error_message(response):
    """Extract an error message from a GitHub response without crashing on non-JSON 5xx pages."""
    try:
        return response.json().get("message", "")
    except ValueError:
        return f"HTTP {response.status_code}: {response.text[:200]}"


def create_pr(org, repo, title, file_updates, client, branch_slug=None):
    """Create a PR with a single commit updating one or more files using the Git Data API."""
    api = f"https://api.github.com/repos/{org}/{repo}"

    # Get default branch and its HEAD commit SHA
    r = client.get(api)
    if r.status_code != 200:
        return None
    default_branch = r.json()["default_branch"]

    r = client.get(f"{api}/git/ref/heads/{default_branch}")
    if r.status_code != 200:
        return None
    base_sha = r.json()["object"]["sha"]

    # Get base tree SHA
    r = client.get(f"{api}/git/commits/{base_sha}")
    if r.status_code != 200:
        return None
    base_tree_sha = r.json()["tree"]["sha"]

    # Create blobs for each file and build tree entries
    tree_entries = []
    for path, content in file_updates:
        r = client.post(f"{api}/git/blobs", json={"content": content, "encoding": "utf-8"})
        if r.status_code not in (200, 201):
            print(f"    Failed to create blob for {path}, aborting PR")
            return None
        tree_entries.append({"path": path, "mode": "100644", "type": "blob", "sha": r.json()["sha"]})

    # Create tree
    r = client.post(f"{api}/git/trees", json={"base_tree": base_tree_sha, "tree": tree_entries})
    if r.status_code not in (200, 201):
        print(f"    Failed to create tree: {_error_message(r)}")
        return None
    tree_sha = r.json()["sha"]

    # Create single commit
    r = client.post(
        f"{api}/git/commits",
        json={"message": title, "tree": tree_sha, "parents": [base_sha]},
    )
    if r.status_code not in (200, 201):
        print(f"    Failed to create commit: {_error_message(r)}")
        return None
    commit_sha = r.json()["sha"]

    # Create (or update stale closed-PR) branch pointing to the commit
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", branch_slug or title).strip("-").lower()[:60].strip("-")
    branch = f"dependabot/github_actions/{slug}"
    r = client.post(f"{api}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit_sha})
    if r.status_code == 422:  # leftover branch from a previously closed/merged PR; safe since no open PR exists
        r = client.patch(f"{api}/git/refs/heads/{branch}", json={"sha": commit_sha, "force": True})
    if r.status_code not in (200, 201):
        print(f"    Failed to create branch: {_error_message(r)}")
        return None

    # Create PR
    r = client.post(
        f"{api}/pulls",
        json={
            "title": title,
            "body": (
                f"{title}\n\n"
                "This PR updates GitHub Actions references in this repository.\n\n"
                "Examples:\n"
                "- Branch: `actions/checkout@main` stays on `@main`\n"
                "- Major tag: `actions/checkout@v4` updates to `@v5`\n"
                "- Specific tag: `astral-sh/setup-uv@v0.5.0` updates to `@v0.9.4`\n"
                "- SHA pinned: `actions/checkout@<sha> # v4.1.0` updates to the latest release SHA and tag comment\n\n"
                "<sub>Made with ❤️ by [Ultralytics Actions](https://www.ultralytics.com/actions)</sub>"
            ),
            "head": branch,
            "base": default_branch,
        },
    )
    if r.status_code in (200, 201):
        return r.json().get("html_url")
    print(f"    Failed to create PR: {_error_message(r)}")
    client.delete(f"{api}/git/refs/heads/{branch}")  # clean up orphaned branch
    return None


def run():
    """Update GitHub Actions versions across organization repos with cached lookups."""
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    org = os.getenv("ORG", "ultralytics")

    if not token:
        raise RuntimeError("GH_TOKEN or GITHUB_TOKEN is required")
    client = Action(token=token, event_data={}, verbose=False)

    # Build visibility filter from env vars (all on by default)
    visibility = {v for v in ("public", "private", "internal") if os.getenv(v.upper(), "true").lower() == "true"}
    if not visibility:
        visibility = {"public", "private", "internal"}
    print(f"🔍 Scanning {', '.join(sorted(visibility))} repos in {org} for outdated GitHub Actions...")

    org_repos = client.paginate(f"https://api.github.com/orgs/{org}/repos", params={"type": "all"}, hard=True)
    repos = sorted(r["name"] for r in org_repos if not r["archived"] and r["visibility"].lower() in visibility)
    print(f"Found {len(repos)} active repos\n")

    cache = {}
    summary = []
    total_prs_created = 0
    total_prs_skipped = 0

    for repo_name in repos:
        print(f"📦 {org}/{repo_name}")

        workflow_files = get_workflow_files(org, repo_name, client)
        if not workflow_files:
            print("  No workflow files found")
            continue

        # Phase 1: collect all updates grouped by (action, new_ref) across all files
        # Key: (action_base_repo, new_ref) -> {title, file_contents: {path: content}}
        updates = {}
        file_cache = {}  # path -> original content

        for path in workflow_files:
            content = get_file_content(org, repo_name, path, client)
            if not content:
                continue
            file_cache[path] = content

            for m in USES_PATTERN.finditer(content):
                action = m.group("action")
                ref = m.group("ref")
                comment = m.group("comment") or ""

                if is_branch(ref):
                    continue

                latest = get_latest_release(action, client, cache)
                update = compute_update(ref, comment, latest)
                if update is None:
                    continue

                new_ref, new_comment = update
                key = ("/".join(action.split("/")[:2]), new_ref)

                if key not in updates:
                    updates[key] = {
                        "new_ref": new_ref,
                        "new_comment": new_comment,
                        "old_versions": set(),
                        "replacements": [],
                    }
                updates[key]["old_versions"].add(ref_version(ref, comment))
                updates[key]["replacements"].append(
                    (path, m.start(), m.end(), m.group("indent"), action, new_ref, new_comment)
                )

        if not updates:
            continue

        # Phase 2: create one PR per action update
        try:
            open_titles = get_open_pr_titles(org, repo_name, client)
        except Exception as e:
            print(f"  ⚠️  Skipping {org}/{repo_name} (failed to list open PRs: {e})")
            continue

        for (action_repo, new_ref), info in updates.items():
            title = make_pr_title(action_repo, new_ref, info["new_comment"], info["old_versions"])

            if title_exists(open_titles, action_repo, new_ref, info["new_comment"], info["old_versions"]):
                print(f"  ⏭️  {title} (PR already exists)")
                total_prs_skipped += 1
                continue

            # Apply replacements per file in reverse position order to preserve offsets
            file_updates = {}
            for path, start, end, indent, action, nref, ncomment in sorted(
                info["replacements"], key=lambda x: x[1], reverse=True
            ):
                content = file_updates.get(path, file_cache[path])
                new_line = f"{indent}{action}@{nref}{ncomment}"
                file_updates[path] = content[:start] + new_line + content[end:]
                print(f"  {path}: {action} -> {nref}{ncomment}")

            branch_slug = f"{action_repo}-{ref_version(new_ref, info['new_comment'])}"
            pr_url = create_pr(org, repo_name, title, list(file_updates.items()), client, branch_slug=branch_slug)
            if pr_url:
                print(f"    ✅ Created PR: {pr_url}")
                summary.append(f"- ✅ [{org}/{repo_name}]({pr_url}): {title}")
                open_titles.add(title)
                total_prs_created += 1
            else:
                print("    ❌ Failed to create PR")

    cached_count = sum(v is not None for v in cache.values())
    print(f"\n📊 Done! Created {total_prs_created} PRs | Skipped {total_prs_skipped} (already open)")
    print(
        f"Cached {cached_count} action versions (saved ~{max(0, len(repos) * cached_count - cached_count)} API lookups)"
    )

    if summary_file := os.getenv("GITHUB_STEP_SUMMARY"):
        lines = [
            "# 🔄 Dependabot - Update GitHub Actions\n",
            f"**Repos scanned:** {len(repos)} | **PRs created:** {total_prs_created} | **Skipped:** {total_prs_skipped} | **Actions cached:** {cached_count}\n",
            *summary,
        ]
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write("\n".join(lines))


if __name__ == "__main__":
    run()
