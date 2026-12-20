# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license
"""Post a Slack alert for a failed GitHub Actions run, with an AI triage of its failed job logs."""

from __future__ import annotations

import os
import re
import signal
from collections import deque
from datetime import datetime
from typing import Literal

import requests

from actions.utils import GITHUB_API_URL, Action, get_response

FAILED_CONCLUSIONS = {"failure", "timed_out"}
TIMEOUT = "The job has exceeded the maximum execution time"  # annotation of a job cancelled at its timeout-minutes
GENERIC_ERRORS = (  # annotations that name no cause: GitHub's for every failed script step, then ./retry's two
    "Process completed with exit code",
    "Step failed after initial attempt and",
    "Attempt timed out after",
)
MAX_LOG_JOBS = 10  # jobs whose logs are read; every failed job is still listed with its URL
LOG_CHARS = 60000  # log tail budget shared by the jobs read, so a single failure gets a deeper tail
MAX_JOB_LOG_CHARS = 20000
MAX_RAW_LOG_BYTES = 4_000_000  # rolling download cap so 100 MB+ training/Playwright logs cannot OOM
LOG_NOISE = re.compile(
    r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)[\d.]*Z |\x1b\[[0-9;]*[A-Za-z]", re.MULTILINE
)  # timestamps, colors
POST_CLEANUP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z Post job cleanup\.", re.MULTILINE)
STALL_SECONDS = 300  # mark multi-minute gaps before stripping timestamps so hung downloads show up in triage
PROMPT = """Triage this failed GitHub Actions run for the maintainers' chat alert, using the run details and failed job logs below.

Reply in GitHub-flavored Markdown in at most 150 words, using only the detail the failure needs, with no headings, tables, emoji (drop any from quoted text) or preamble:
- Line 1: `**<Bug|Transient|Unclear>** - <what failed and its decisive error, in one short sentence>`
  - Bug: a re-run of the same commit would fail again until something changes, such as the code, tests, build configuration, workflow or a dependency release.
  - Transient: every failed job is explained by the available logs and a re-run would likely pass, such as a network, registry or rate-limit error, or a runner fault like a lost runner connection. A logged timeout or multi-minute stall waiting on an external service or download, such as a database connection, file download or a remote job that never leaves its starting state, explains its failure, and GitHub's notice that the runner lost communication with the server explains a job that left no log. Missing or unexplained failures require Unclear, even if other jobs look transient.
  - Unclear: the logs do not show the cause, for example when they are cut off or missing.
  - If jobs fail for different reasons, Line 1 covers the most actionable one (Bug, then Unclear, then Transient).
- Then up to 4 bullets as needed: decisive evidence, the likely root cause, a fix or next diagnostic check, and any other distinct failure. Distinguish confirmed facts from hypotheses and say when the logs do not establish the cause. Group matrix jobs that fail the same way.

Rules:
- Ground every claim in the run details or logs. The cause is the earliest error the failure follows from; errors the run recovered from, such as retried downloads, are noise, and later test failures, teardown errors and lines like "Process completed with exit code 1" are its symptoms.
- Quote errors, test names and identifiers in inline code.
- Link each failed job you name to its job URL. Link only the URLs in the run details, or a repository file named in the logs as {repo_url}/blob/{sha}/<path>#L<line> with <path> relative to the repository root (drop runner checkout prefixes like /home/runner/work/<name>/<name>/). Never invent URLs, issue or PR numbers, versions or commands."""
NO_RERUN = """- Never suggest re-running this run: a re-run repeats its older commit and can undo newer work, such as rolling back a later deploy. To run it again, suggest a new run on the branch's current head."""


def _read_bounded_bytes(response) -> bytes:
    """Read at most the trailing MAX_RAW_LOG_BYTES of a streamed HTTP response (or raw content on mocks)."""
    if not isinstance(response, requests.Response):
        return response.content[-MAX_RAW_LOG_BYTES:]
    buf, total = deque(), 0
    try:
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            buf.append(chunk)
            total += len(chunk)
            while total > MAX_RAW_LOG_BYTES and len(buf) > 1:
                total -= len(buf.popleft())
    finally:
        response.close()
    return b"".join(buf)[-MAX_RAW_LOG_BYTES:]


def get_log_tail(event: Action, repo: str, job_id: int, chars: int) -> str:
    """Return the end of a job's log before post-job cleanup, led by the lines before each earlier error annotation, or
    the job's annotations when GitHub kept no log.
    """
    r = event.get(f"{GITHUB_API_URL}/repos/{repo}/actions/jobs/{job_id}/logs", stream=True)
    if r.status_code != 200:  # a runner that lost contact uploads no log, but its annotation still says why
        if isinstance(r, requests.Response):
            r.close()
        notes = event.get(f"{GITHUB_API_URL}/repos/{repo}/check-runs/{job_id}/annotations")
        messages = [note["message"] for note in notes.json()] if notes.status_code == 200 else []
        return "\n".join([f"(log unavailable: HTTP {r.status_code})", *messages])
    prev = None

    def _strip(m: re.Match) -> str:
        nonlocal prev
        if ts_str := m.group(1):
            try:
                ts = datetime.fromisoformat(ts_str)
            except ValueError:
                return ""
            marker = (
                f"[stalled {gap // 60}m{gap % 60:02d}s]\n"
                if prev and (gap := int((ts - prev).total_seconds())) >= STALL_SECONDS
                else ""
            )
            prev = ts
            return marker
        return ""

    # Served as text/plain without a charset, which requests reads as Latin-1
    raw = _read_bounded_bytes(r).decode(errors="replace")
    # Only strip from the last anchored Post job cleanup line, and keep post-step logs if a post step itself failed
    cleanups = list(POST_CLEANUP.finditer(raw))
    if cleanups and "##[error]" not in raw[cleanups[-1].start() :]:
        raw = raw[: cleanups[-1].start()]
    log = LOG_NOISE.sub(_strip, raw)
    errors = [m.end() for m in re.finditer(r"##\[error\].*", log[: -chars // 2])][-max(1, chars // 4000) :]
    if len(log) > chars and errors:  # a long log's tail misses failures annotated earlier, such as pytest's
        room, start, parts = chars // 2 // len(errors), 0, []
        for end in errors:
            parts.append(log[max(start, end - room) : end])
            start = end
        return "\n[...]\n".join([*parts, log[-chars // 2 :]])
    return log[-chars:]


def get_failed_jobs(event: Action, run: dict) -> list[dict]:
    """Return the run attempt's failed jobs, marking a job GitHub cancelled at its timeout-minutes as timed_out."""
    repo = run["repository"]["full_name"]
    jobs = event.paginate(f"{run['url']}/attempts/{run['run_attempt']}/jobs", key="jobs", hard=True)
    for job in jobs:  # only an annotation, listed first, tells a timeout from a manual or concurrency cancel
        if job.get("conclusion") == "cancelled":
            notes = event.get(f"{GITHUB_API_URL}/repos/{repo}/check-runs/{job['id']}/annotations")
            if notes.status_code == 200 and any(TIMEOUT in note["message"] for note in notes.json()):  # checks: read
                job["conclusion"] = "timed_out"
    return [job for job in jobs if job.get("conclusion") in FAILED_CONCLUSIONS]


def failure_signature(event: Action, run: dict, failed: list[dict] | None = None) -> set | None:
    """Return a run attempt's failed jobs with their failed steps and error annotations, GitHub's record of each error,
    or None when a failed job's errors are unreadable or only generic lines, which tell no causes apart.
    """
    repo, signature = run["repository"]["full_name"], set()
    for job in get_failed_jobs(event, run) if failed is None else failed:
        notes = event.get(f"{GITHUB_API_URL}/repos/{repo}/check-runs/{job['id']}/annotations")
        errors = tuple(
            sorted(
                note["message"]
                for note in (notes.json() if notes.status_code == 200 else [])
                if note.get("annotation_level") == "failure" and not note["message"].startswith(GENERIC_ERRORS)
            )
        )
        if not errors:
            return None
        steps = (s["name"] for s in job.get("steps") or [] if s.get("conclusion") in {*FAILED_CONCLUSIONS, "cancelled"})
        signature.add((job["name"], tuple(sorted(steps)), errors))
    return signature or None  # no failed job, such as a manual cancel, matches nothing


def repeats_previous_failure(
    event: Action, run: dict, failed: list[dict] | None = None, rerun: bool | str = False
) -> bool:
    """Return True when the workflow's previous completed run of this event and branch failed the same way in an attempt
    that alerted. A run cancelled at a job timeout never counts, so a job that times out every run alerts every run.
    """
    if not run.get("head_branch"):  # tag/deleted-branch runs have no branch to compare against
        return False
    url = f"{GITHUB_API_URL}/repos/{run['repository']['full_name']}/actions/workflows/{run['workflow_id']}/runs"
    params = {"event": run["event"], "branch": run["head_branch"], "status": "completed", "per_page": 10}
    runs = event.get(url, params=params, hard=True).json()["workflow_runs"]
    previous = next((r for r in runs if r["run_number"] < run["run_number"]), None)
    if (
        not previous
        or previous["conclusion"] not in FAILED_CONCLUSIONS
        # as run() gates: a manual rerun's attempt never alerts, only the first or the App's own rerun
        or not (
            previous["run_attempt"] == 1
            or (
                previous["run_attempt"] == 2
                and bool(rerun)
                and (previous.get("triggering_actor") or {}).get("type") == "Bot"
            )
        )
    ):
        return False
    return (signature := failure_signature(event, run, failed)) is not None and signature == failure_signature(
        event, previous
    )


def analyze_run(event: Action, run: dict, rerun: bool | str = False, failed: list[dict] | None = None) -> str:
    """Return a Markdown triage of the run's failed jobs, or an empty string without an API key or a failed job."""
    if event.should_skip_llm():
        return ""
    failed = get_failed_jobs(event, run) if failed is None else failed
    if not failed:
        return ""

    repo = run["repository"]["full_name"]
    sha, repo_url = run["head_sha"], run["repository"]["html_url"]
    title = ((run.get("head_commit") or {}).get("message") or "").split("\n")[0]
    details = [
        f"Repository: {repo}",
        f"Workflow: {run['name']} run #{run['run_number']} ({run['event']} on {run['head_branch']}): {run['html_url']}",
        f"Commit: {repo_url}/commit/{sha} {title}",
        f"Attempt: {run['run_attempt']}, conclusion: {run.get('conclusion')}",
        "Failed jobs:",
    ]
    for job in failed:
        step = next(
            (s["name"] for s in job.get("steps") or [] if s.get("conclusion") in {*FAILED_CONCLUSIONS, "cancelled"}),
            None,
        )
        details.append(f"- {job['name']} ({job['conclusion']}{f', step: {step}' if step else ''}): {job['html_url']}")
    read = failed[:MAX_LOG_JOBS]
    chars = min(MAX_JOB_LOG_CHARS, LOG_CHARS // len(read))
    logs = [f"### Log tail: {job['name']}\n{get_log_tail(event, repo, job['id'], chars)}" for job in read]

    rules = PROMPT.format(repo_url=repo_url, sha=sha) + ("" if rerun else f"\n{NO_RERUN}")  # no rerun opt-in
    prompt = "\n\n".join([rules, "\n".join(details), *logs])
    # A user message, not a system one: get_response appends Ultralytics-specific guidance to system prompts
    analysis = get_response([{"role": "user", "content": prompt}], check_links=False).strip()
    return resolve_file_links(event, repo, sha, repo_url, analysis)


def resolve_file_links(event: Action, repo: str, sha: str, repo_url: str, markdown: str) -> str:
    """Point each repository file link at a path in the run's commit, read from one tree request: a path that is the
    unique suffix of a file (a Docker build-context or job working-directory path) links that file, and a path that
    matches no file keeps its text without a link.
    """
    link = re.compile(rf"\[([^\]]+)\]\({re.escape(repo_url)}/blob/{sha}/([^)#\s]+)(#L\d+(?:-L\d+)?)?\)")
    if not link.search(markdown):
        return markdown
    try:  # the triage is already paid for: an unreadable tree, or the analysis deadline, keeps its links as they are
        response = event.get(f"{GITHUB_API_URL}/repos/{repo}/git/trees/{sha}", params={"recursive": 1})
        tree = response.json() if response.status_code == 200 else {}
    except (requests.RequestException, RuntimeError):
        return markdown
    if tree.get("truncated") or "tree" not in tree:  # a partial tree past 100,000 entries cannot verify a path
        return markdown
    paths = {item["path"] for item in tree["tree"] if item["type"] == "blob"}

    def resolve(match: re.Match) -> str:
        text, path, line = match[1], match[2], match[3] or ""
        if path not in paths:
            suffixed = [p for p in paths if p.endswith(f"/{path}")]
            if len(suffixed) != 1:
                return text
            path = suffixed[0]
        return f"[{text}]({repo_url}/blob/{sha}/{path}{line})"

    return link.sub(resolve, markdown)


def _escape_slack(text: str) -> str:
    """Escape Slack mrkdwn control characters."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_mrkdwn(markdown: str) -> str:
    """Convert the Markdown bullets, bold and links of a model reply to Slack mrkdwn."""
    text = _escape_slack(markdown)
    text = re.sub(r"^([ \t]*)[-*+] ", r"\1• ", text, flags=re.MULTILINE)
    text = re.sub(r"(`[^`\n]+`)|\*\*(.+?)\*\*", lambda m: m.group(1) or f"*{m.group(2)}*", text)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"<\2|\1>", text)


def run(
    event: Action | None = None,
    slack_webhook: str | None = None,
    mention: str = "",
    analysis_timeout: int = 0,
    rerun: bool | Literal["always"] = False,
):
    """Alert a failed run with its triage, or retry it once and alert only if the retry fails too."""
    source = event.event_data.get("workflow_run") if event else None
    event = event or Action()
    # Only failures alert, and of reruns only the one this App requested: a manual rerun already follows an alert
    if source and (
        source["conclusion"] not in {*FAILED_CONCLUSIONS, "cancelled"}
        or source["run_attempt"] > 2
        or (source["run_attempt"] == 2 and (not rerun or (source.get("triggering_actor") or {}).get("type") != "Bot"))
    ):
        return
    if source:
        workflow_name = _escape_slack(source["name"]).replace("*", "∗")
        text = (
            f"{mention + ' ' if mention else ''}*{workflow_name}* ❌ "
            f"`{source['repository']['full_name']}`  <{source['html_url']}|*Run*>"
        )
    else:
        text = os.environ["ALERT_TEXT"]
    if analysis_timeout:  # the App runs this in a dedicated Unix child process

        def expire_analysis(_signum, _frame):
            raise RuntimeError("Failure analysis deadline exceeded")

        previous_handler = signal.signal(signal.SIGALRM, expire_analysis)
        signal.alarm(analysis_timeout)
    cancelled_skip = False
    try:
        run_info = (
            source
            or event.get(
                f"{GITHUB_API_URL}/repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}",
                hard=True,
            ).json()
        )
        always_rerun_first = bool(source and rerun == "always" and source["run_attempt"] == 1)
        failed = (
            None if always_rerun_first and source["conclusion"] != "cancelled" else get_failed_jobs(event, run_info)
        )
        # A cancelled run alerts only when a job hit its timeout-minutes, not on a manual or concurrency cancel
        if source and source["conclusion"] == "cancelled" and all(j["conclusion"] != "timed_out" for j in failed or []):
            cancelled_skip = True
        elif not always_rerun_first and repeats_previous_failure(event, run_info, failed, rerun=rerun):
            print(f"Skipping alert for {run_info['html_url']}: the previous run failed the same way and alerted")
            return
        elif always_rerun_first:
            analysis = ""
        else:
            analysis = analyze_run(event, run_info, rerun, failed)
    except Exception as e:  # the alert matters more than its analysis
        if source and source["conclusion"] == "cancelled":
            return  # unverified cancelled run must not alert as a job timeout
        print(f"::warning::Failure analysis skipped: {e}")
        analysis = ""
    finally:
        if analysis_timeout:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous_handler)
    if cancelled_skip:
        return
    if source:
        if source["run_attempt"] == 2:
            text += f"\n*Failed on both attempts*: the automatic <{source['html_url']}/attempts/2|rerun> failed too."
        elif rerun == "always" or (rerun and analysis.startswith("**Transient** -")):
            try:
                if event.get(source["url"], hard=True).json()["run_attempt"] != 1:
                    return  # already rerun, by hand or by a retried task, and that attempt owns the result
                event.post(f"{source['url']}/rerun-failed-jobs", hard=True)
                print(
                    f"Rerun requested for {source['html_url']}; Slack alerts only if attempt 2 fails too.\n{analysis}"
                )
                return
            except requests.RequestException as e:
                if rerun == "always":
                    raise  # Cloud Tasks retries dispatch; only a completed rerun may alert.
                print(f"::warning::Automatic rerun unavailable: {e}")
                text += "\nAutomatic rerun could not be confirmed; check the linked run."
    if analysis:
        if summary_file := os.getenv("GITHUB_STEP_SUMMARY"):
            with open(summary_file, "a", encoding="utf-8") as f:
                f.write(f"## Failure Analysis\n\n{analysis}\n")
        text += "\n" + to_mrkdwn(analysis)
    print(text)
    requests.post(slack_webhook or os.environ["SLACK_WEBHOOK"], json={"text": text}, timeout=30).raise_for_status()


if __name__ == "__main__":
    run()
