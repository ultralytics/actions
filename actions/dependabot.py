# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license
"""Update GitHub Actions versions across organization repositories with cached version resolution."""

import hashlib
import os
import re

from actions.utils import ACTIONS_CREDIT, GITHUB_API_URL, Action

# Matches: `uses: owner/repo@ref` or `uses: owner/repo/path@ref` with optional `# comment` (handles LF and CRLF)
USES_PATTERN = re.compile(
    r"^(?P<indent>[ \t]*-?[ \t]*uses:(?:[ \t]+|(?:[ \t]*\r?\n)+[ \t]+))(?P<action>[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._/-]*)?)@(?P<ref>[^\s#]+?)(?P<comment>[ \t]+#[^\r\n]*)?[ \t]*(?=\r?$)",
    re.MULTILINE,
)


def is_sha(ref):
    """Check if a reference is a full SHA (40 hex chars)."""
    return bool(re.fullmatch(r"[0-9a-f]{40}", ref))


def is_branch(ref):
    """Check if a reference is likely a branch name (not a version tag or SHA)."""
    return not is_sha(ref) and not re.match(r"^v?\d", ref) and "release" not in ref


def parse_version(ref):
    """Parse a stable major.minor.patch ref into a comparable version tuple, or None."""
    return tuple(int(x) for x in ref.lstrip("v").split(".")) if re.fullmatch(r"v?\d+\.\d+\.\d+", ref) else None


def is_newer_version(current_ref, latest_ref):
    """Check if latest_ref is semantically newer than current_ref."""
    current, latest = parse_version(current_ref), parse_version(latest_ref)
    return bool(current and latest and latest > current)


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

    r = client.get(f"{GITHUB_API_URL}/repos/{repo}/releases/latest")
    if r.status_code != 200:
        print(f"  Could not resolve latest version for {repo}")
        if r.status_code in {404, 410}:  # only cache definitive missing-release responses, not transient outages
            cache[repo] = None
        return None

    tag = r.json().get("tag_name", "")
    if not parse_version(tag):
        cache[repo] = None
        return None

    # Resolve tag to commit SHA (handles annotated tags)
    sha = None
    if (r2 := client.get(f"{GITHUB_API_URL}/repos/{repo}/git/ref/tags/{tag}")).status_code == 200:
        obj = r2.json().get("object", {})
        if obj.get("type") == "tag":
            r3 = client.get(obj["url"])
            sha = r3.json().get("object", {}).get("sha") if r3.status_code == 200 else None
        else:
            sha = obj.get("sha")

    # Check if the major-only tag exists (e.g., 'v8' for release 'v8.0.0')
    major_tag = tag.split(".", 1)[0]
    has_major = client.get(f"{GITHUB_API_URL}/repos/{repo}/git/ref/tags/{major_tag}").status_code == 200
    cache[repo] = {"tag": tag, "sha": sha, "major_tag": major_tag if has_major else None}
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
        if is_newer_version(latest_tag, ref_version(current_ref, comment)):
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
    api = f"{GITHUB_API_URL}/repos/{org}/{repo}/contents"
    r = client.get(f"{api}/.github/workflows")
    files = (
        [f["path"] for f in r.json() if isinstance(f, dict) and f.get("name", "").endswith((".yml", ".yaml"))]
        if r.status_code == 200
        else []
    )
    return files + [n for n in ("action.yml", "action.yaml") if client.get(f"{api}/{n}").status_code == 200]


def get_file_content(org, repo, path, client):
    """Fetch raw file content from a repo."""
    headers = {**client.headers, "Accept": "application/vnd.github.v3.raw"}
    r = client.get(f"{GITHUB_API_URL}/repos/{org}/{repo}/contents/{path}", headers=headers)
    return r.text if r.status_code == 200 else None


def make_pr_title(action, new_ref, new_comment="", old_versions=None):
    """Generate a Dependabot-style PR title for an action update."""
    new_ver = ref_version(new_ref, new_comment)
    if not old_versions:
        return f"Bump {action} to {new_ver} in /.github/workflows"
    old_ver = next(iter(old_versions)) if len(old_versions) == 1 else "various versions"
    return f"Bump {action} from {old_ver} to {new_ver} in /.github/workflows"


def title_exists(open_titles, action, new_ref, new_comment, old_versions):
    """Check if an equivalent PR title is already open."""
    new_ver = re.escape(ref_version(new_ref, new_comment))
    action = re.escape(action)
    pattern = re.compile(rf"^Bump {action} (?:to|from .+ to) {new_ver} in /\.github/workflows$")
    return any(pattern.fullmatch(title) for title in open_titles)


def get_open_pr_titles(org, repo, client):
    """Get titles of all open PRs in a repo."""
    prs = client.paginate(f"{GITHUB_API_URL}/repos/{org}/{repo}/pulls", params={"state": "open"}, hard=True)
    return {pr["title"] for pr in prs}


GROUPED_PR_TITLE = "Bump GitHub Actions in /.github/workflows"


def create_pr(org, repo, title, file_updates, client, changes=None, branch_key=""):
    """Create a PR with a single commit updating one or more files using the Git Data API."""
    api = f"{GITHUB_API_URL}/repos/{org}/{repo}"

    def _call(method, path, label="", **kwargs):
        r = getattr(client, method)(f"{api}{path}", **kwargs)
        if r.status_code in (200, 201):
            return r.json()
        if label:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = f"HTTP {r.status_code}: {r.text[:200]}"
            print(f"    Failed to {label}: {msg}")
        return None

    if not (repo_info := _call("get", "")):
        return None
    default_branch = repo_info["default_branch"]
    if not (ref_info := _call("get", f"/git/ref/heads/{default_branch}")):
        return None
    base_sha = ref_info["object"]["sha"]
    if not (commit_info := _call("get", f"/git/commits/{base_sha}")):
        return None

    tree_entries = []
    for path, content in file_updates:
        if not (
            blob := _call(
                "post", "/git/blobs", f"create blob for {path}", json={"content": content, "encoding": "utf-8"}
            )
        ):
            return None
        tree_entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})

    if not (
        tree := _call(
            "post", "/git/trees", "create tree", json={"base_tree": commit_info["tree"]["sha"], "tree": tree_entries}
        )
    ):
        return None
    if not (
        commit := _call(
            "post", "/git/commits", "create commit", json={"message": title, "tree": tree["sha"], "parents": [base_sha]}
        )
    ):
        return None

    suffix = hashlib.sha256((branch_key or title).encode()).hexdigest()[:8]
    prefix = re.sub(r"[^a-zA-Z0-9]+", "-", title).strip("-").lower()[:51].strip("-")
    branch = f"dependabot/github_actions/{f'{prefix}-{suffix}' if prefix else suffix}"
    if _call("post", "/git/refs", "create branch", json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]}) is None:
        return None

    summary_block = ("\n\nUpdates:\n" + "\n".join(changes)) if changes else ""
    body = (
        f"{title}\n\nThis PR updates GitHub Actions references in this repository.{summary_block}\n\nExamples:\n"
        "- Branch: `actions/checkout@main` stays on `@main`\n"
        "- Major tag: `actions/checkout@v4` updates to `@v5`\n"
        "- Specific tag: `astral-sh/setup-uv@v0.5.0` updates to `@v0.9.4`\n"
        f"- SHA pinned: `actions/checkout@<sha> # v4.1.0` updates to the latest release SHA and tag comment\n\n{ACTIONS_CREDIT}"
    )
    pr = _call(
        "post", "/pulls", "create PR", json={"title": title, "body": body, "head": branch, "base": default_branch}
    )
    return pr.get("html_url") if pr else None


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

    org_repos = client.paginate(f"{GITHUB_API_URL}/orgs/{org}/repos", params={"type": "all"}, hard=True)
    repos = sorted(r["name"] for r in org_repos if not r["archived"] and r["visibility"].lower() in visibility)
    print(f"Found {len(repos)} active repos\n")

    cache = {}
    summary = []
    failed_repos = []
    total_prs_created = 0
    total_prs_skipped = 0

    for repo_name in repos:
        print(f"📦 {org}/{repo_name}")
        try:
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

            # Phase 2: create a single PR per repository covering all pending action updates
            open_titles = get_open_pr_titles(org, repo_name, client)
            if GROUPED_PR_TITLE in open_titles:
                print(f"  ⏭️  {GROUPED_PR_TITLE} (PR already exists)")
                total_prs_skipped += 1
                continue

            pending = {}
            for key, info in updates.items():
                action_repo, new_ref = key
                single_title = make_pr_title(action_repo, new_ref, info["new_comment"], info["old_versions"])
                if title_exists(open_titles, action_repo, new_ref, info["new_comment"], info["old_versions"]):
                    print(f"  ⏭️  {single_title} (PR already exists)")
                    total_prs_skipped += 1
                    continue
                pending[key] = info

            if not pending:
                continue

            if len(pending) == 1:
                (action_repo, new_ref), info = next(iter(pending.items()))
                title = make_pr_title(action_repo, new_ref, info["new_comment"], info["old_versions"])
                branch_key = ""
            else:
                title = GROUPED_PR_TITLE
                branch_key = "\n".join(f"{a}@{r}" for a, r in sorted(pending))

            changes = [
                f"- `{a}`: {next(iter(info['old_versions'])) if len(info['old_versions']) == 1 else 'various versions'} -> {ref_version(r, info['new_comment'])}"
                for (a, r), info in sorted(pending.items())
            ]

            # Apply all replacements per file in reverse position order to preserve offsets
            file_updates = {}
            for path, start, end, indent, action, nref, ncomment in sorted(
                (rep for info in pending.values() for rep in info["replacements"]),
                key=lambda x: (x[0], x[1]),
                reverse=True,
            ):
                content = file_updates.get(path, file_cache[path])
                new_line = f"{indent}{action}@{nref}{ncomment}"
                file_updates[path] = content[:start] + new_line + content[end:]
                print(f"  {path}: {action} -> {nref}{ncomment}")

            pr_url = create_pr(
                org, repo_name, title, list(file_updates.items()), client, changes=changes, branch_key=branch_key
            )
            if pr_url:
                print(f"    ✅ Created PR: {pr_url}")
                summary.append(f"- ✅ [{org}/{repo_name}]({pr_url}): {title}")
                total_prs_created += 1
            else:
                summary.append(f"- ❌ {org}/{repo_name}: failed to create PR: {title}")
                failed_repos.append(f"{org}/{repo_name}: failed to create PR: {title}")
        except Exception as e:
            print(f"  ⚠️  Skipping {org}/{repo_name} ({e})")
            summary.append(f"- ❌ {org}/{repo_name}: {e}")
            failed_repos.append(f"{org}/{repo_name}: {e}")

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

    if failed_repos:
        raise RuntimeError(f"{len(failed_repos)} repo failure(s): " + "; ".join(failed_repos))


if __name__ == "__main__":
    run()
