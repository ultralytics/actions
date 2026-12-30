# Failure Alert Action

Post a Slack alert when a workflow run fails, with an AI triage of the failed job logs under it: a **Bug**, **Transient** or **Unclear** verdict with what failed and the decisive error, then up to four bullets covering evidence, likely cause, a fix or next diagnostic check, and other distinct failures, linked to the failing jobs and source lines. It works for any repository, language and test framework.

## GitHub App integration

Ultralytics repositories can opt in centrally through `FAILURE_ALERTS` in the [GitHub App](https://github.com/ultralytics/automations/blob/main/assistant/google/cloud/run/actions/main.py). Each entry selects the repository, stable workflow ID, source events, automatic rerun eligibility, Slack destination, and mention. No observer workflow or notification job is needed in the watched repository; changing the workflow's display name does not affect its opt-in.

The App passes the completed `workflow_run` and its installation token to this same module. An explicit `rerun=True` opt-in and an initial **Transient** verdict covering every failed job request one failed-jobs rerun. The App opts in CI/Playwright checks; deployment, publishing, and business/report workflows alert immediately because replaying older deployments can roll back newer ones and business outputs may repeat. **Bug**, **Unclear**, missing AI credentials, or failed analysis posts immediately. A rerun that passes posts nothing, and one that fails posts a single alert noting both attempts, with the triage of attempt 2; no further automatic retry is started. Manual reruns post nothing: they follow an alert, or whoever started them owns the result. A rejected verdict-based retry request posts an alert immediately. With `rerun="always"`, the App requests the rerun before analysis and leaves dispatch errors to Cloud Tasks. Only a failed automatic rerun posts to Slack.

The App needs `Actions: write`, `Checks: read` (for job-timeout detection, runner-lost fallback annotations, and persistent-failure deduplication), `Contents: read` (to verify source file links), a `workflow_run` webhook subscription, and the configured Slack webhooks. See the [App deployment instructions](https://github.com/ultralytics/automations/blob/main/assistant/google/cloud/run/README.md#github-app-failure-alerts). Remove existing failure notifications when enabling this integration to avoid duplicates. Release announcements and other intentional Slack messages stay in their owners.

## Composite action usage

Add a job that `needs` the jobs to watch and runs only when one of them fails:

```yaml
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: make test

  alert:
    needs: [test]
    if: always() && contains(needs.*.result, 'failure') && github.event_name != 'pull_request' && github.run_attempt == '1'
    runs-on: ubuntu-latest
    permissions:
      actions: read # read the failed job logs
      checks: read # read job annotations for timeout detection and repeat-failure deduplication
      contents: read # verify source file links on private repositories
    steps:
      - uses: ultralytics/actions/failure-alert@main
        with:
          slack_webhook: ${{ secrets.SLACK_WEBHOOK_URL }}
          mention: "<!subteam^S0123456789>" # Optional: Slack user group, <!here> or <@USER_ID>
          openai_api_key: ${{ secrets.OPENAI_API_KEY }} # or anthropic_api_key / gemini_api_key (plus optional openai_base_url)
```

The job's `if:` decides which events and branches alert. The action only posts on the first run attempt; re-runs stay silent.

## Inputs

| Input               | Description                                                                                              | Required | Default                         |
| ------------------- | -------------------------------------------------------------------------------------------------------- | -------- | ------------------------------- |
| `slack_webhook`     | Slack [incoming webhook](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/) URL | Yes      | -                               |
| `mention`           | Slack mention to start the alert with                                                                    | No       | -                               |
| `openai_api_key`    | OpenAI API key (or API key for a custom `openai_base_url` endpoint)                                      | No       | -                               |
| `openai_base_url`   | Custom OpenAI-compatible Chat Completions base URL (DeepSeek, Kimi, Z.ai, Qwen, Xiaomi MiMo, OpenRouter) | No       | -                               |
| `anthropic_api_key` | Anthropic API key for the failure analysis                                                               | No       | -                               |
| `gemini_api_key`    | Google Gemini API key for the failure analysis                                                           | No       | -                               |
| `model`             | Model for the failure analysis                                                                           | No       | Auto-detected from the API keys |
| `token`             | GitHub token that can read the run's job logs (`actions: read`)                                          | No       | `${{ github.token }}`           |

## Output

A Slack message that keeps the usual one-line alert, with ❌ as its only emoji, followed by up to 150 words of triage. Simple failures stay brief; more complex failures can include supporting evidence and next steps, for example:

```text
@ci-team CI ❌ org/repo  Run
Bug - Tests (ubuntu-latest, 3.12) fails 4 tests with TypeError: expected str, not NoneType
• The four failures all reach config.py with path=None after the commit made path required
• Update those callers to supply a path, then rerun the affected tests
```

In Slack, Run, the job names and the source files are links. The triage is also written to the job summary.

## How It Works

1. Lists the run's failed jobs (`failure` or `timed_out`) with their failed step.
2. Reads the end of each failed job's log up to post-job cleanup, where the error usually is, for up to 10 jobs. The jobs share a 60,000-character budget, with timestamps and color codes removed.
3. Sends the run details (workflow, event, branch, commit and job links) and the log tails to the model with a triage prompt that is independent of language and tooling.
4. Posts the alert line and the triage, converted to Slack mrkdwn.

## Notes

- **On the first attempt, the alert posts even if analysis fails**: without an API key, the action skips the analysis and posts the alert line alone. When the run or its job list can't be read, or the model call or uv setup fails, it does the same and logs a warning. A job log that can't be read is marked unavailable, and the analysis uses the rest.
- **Run it in its own job**: a job's log is only readable once the job ends, so a `failure()` step inside the failing job cannot analyze that job.
- **Persistent failures alert once**: if the previous completed run of the same workflow, event, and branch already alerted with the exact same failed jobs, steps, and non-generic failure annotations, the repeat alert is suppressed until the errors change.
- **Data sent to the model**: the failed job log tails go to the chosen AI provider. GitHub masks registered secrets in logs; leave all AI API keys unset to send the alert without analysis.
