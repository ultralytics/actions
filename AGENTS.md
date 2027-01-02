# AGENTS.md

## Core Principles

**Delete > Replace > Add.** The best change removes code, the next best edits what exists, and new code is the last resort, because every line kept costs review, maintenance and runtime. Duplicated code, and work spent improving code that should not exist, are our most common failures. Apply these to code you write and to code you review:

1. **Question it first.** Reason from first principles, not from the code or request as given: what real problem does this solve, and what breaks without it? Never optimize, extend or fix something that should not exist. When it solves no real problem for anyone, outside users included, delete it if it is in scope, otherwise say so before building on it.
2. **Deduplicate: modify existing code before adding new code.** Most duplication is new code written where existing code should have changed. Before adding a function, component, route, setting, workflow or file, search the whole repository for code that already does the job or nearly does it. Search for what the code does (the calls, constants, messages and strings it would contain), because a copy rarely has the same name. Then change that code to cover the new case: add a parameter or hook, or extract the shared part and call it from both places. Never copy a function, parent method or component to change one step, and never paste the same block into several places. When you add a shared owner, move every existing copy to it and delete the old code in the same PR. When the same change belongs in two copies, merge them first. Before opening a PR, compare every addition with the rest of the diff and with existing code outside it, and merge any copies. Keep two similar pieces only when they must behave differently, cannot share code, or merging them would leave more code, never because merging them is more work.
3. **Fix causes, not symptoms, without growing the code.** Change the code that causes the problem instead of hiding it behind a guard, flag, retry or `try/except`, or keeping two copies of state in sync. A bug fix should add no net lines of code, not counting docs and comments: correct the faulty lines, or delete what made the bug possible. If it cannot, add the fewest lines that solve it, and be able to say what breaks without each one.
4. **Keep it small: every line must earn its place.** Build the simplest complete solution to the problem at hand: no speculative options, compatibility shims, helpers with one caller, handling for states that cannot occur, or unrelated cleanup. There is no fixed line limit, but the more code a PR adds, not counting docs and comments, the stronger its reason must be for why it cannot be smaller. Add a test only for a high-risk path that existing tests miss.
5. **Keep it fast.** Do not add latency, memory, network calls, bundle size or cost that the result does not need. Look for repeated work, extra requests and queries, and sequential calls that could be batched. When you touch a hot path or claim a speedup, measure the complete operation before and after, and drop an optimization that does not earn its code.
6. **Ship it working.** Keep existing behavior unless removing it is the point of the change and the evidence shows nobody needs it. Run the real changed path, but never against production, remove everything the change leaves unused, and say what you did not verify.

**Review gate: duplication comes first, before looking for bugs.** Take each function, method, component, route, script and block of several lines the diff under review adds, one by one but with the searches batched, and search for its twin as principle 2 describes: in the rest of its file and parent class, elsewhere in the diff, and in the rest of the repository. Report every twin as a blocking finding, with the other copy's `file:line` and the change that leaves one owner, unless the code shows that a principle 2 exception applies. Then ask whether each addition should exist at all, whether deleting or modifying existing code would have been enough, and whether it makes anything measurably slower than the result needs. Those are blocking findings too, never suggestions. Judge the code, not the PR's title or description: they may be missing, outdated or wrong, and that is never a finding.

**Follow-up reviews finish a review, they do not start it over.** Check that earlier findings are settled, then review everything that changed since the last review as strictly as the first time, including fixes the reviewer asked for. On code that was already reviewed, raise something new only if it is HIGH or CRITICAL. Accept a maintainer's decision, and any rejection that holds up in the code. In every review, give the smallest fix for each finding, preferably one that deletes or changes lines, and never ask for a guard, option, test or abstraction that the problem does not need.

## PR Workflow

Work on a feature branch in a new git worktree (`git fetch origin main && git worktree add --no-track ../<name> -b <branch> origin/main`), because the primary checkout may hold in-flight work. Read your full diff against the Core Principles and fix what you find, then open a PR. Never push to `main` and never force-push. After opening a PR:

1. **Wait for the `actions` check and the review**, then pull. The check pushes an auto-format commit when needed. `UltralyticsAssistant` posts the opening review, except on PRs opened by bots or by that account. Every push runs the check, so a green check does not mean that a review you requested has arrived: look for the review itself.
2. **Handle every finding**, from `UltralyticsAssistant` and from people, suggestions included. Check each one against the code and the Core Principles first, since reviewers can be wrong:
   - **Accept:** fix it at its owner, everywhere it applies, push all fixes together, and reply with the commit.
   - **Reject:** reply with the evidence. Reject a finding whose fix would add code for a case that does not happen.
   - **Do not let fixes grow the PR.** Look first for the fix that deletes or changes code. When a round of fixes adds more code than it removes, ask whether the code that attracts the findings should exist at all.

   Reply in the finding's own thread and resolve it, or in the PR discussion if it has no thread. When you reject a person's finding, leave it for them to resolve. Silence is not an answer: the next review reads those replies.

3. **Request a new review** (`gh pr edit <number> --add-reviewer UltralyticsAssistant`) once your fixes are pushed, your replies are posted and the `actions` check for that push has finished, because a push does not start one. Then repeat from step 1. Skip it on that account's own PRs, when its last review left nothing blocking open on the live head, or when no commit or reply followed that review. Make **at most 3 requests per PR**, counting everyone's. Never flip code back and forth between findings: keep the version that fits the Core Principles and say why in the thread. Handle the last requested review like the others, then stop requesting. If a serious finding is still open, the approach is usually wrong: reconsider the change from principle 1, and comment on the PR with what is open and what you recommend, for a maintainer to decide.
4. **Read the full diff once more** against the Core Principles, or have a fresh agent do it when the automated review failed or did not run. Call the PR ready, or merge it, only when that read is clean on the live head, checks pass, every finding is answered, and no serious finding or person's objection is open.
5. **Share the branch.** Bots and people push to it too: `git pull --rebase` before pushing, and never reset or revert commits you did not author.
6. **Clean up after the merge:** remove the PR's worktree and branch, and fast-forward local `main` if nobody is working in it.

## How it runs

Every merge to `main` goes live at once for the first two of these three consumers:

- **`action.yml` and the sub-actions** (`<name>/action.yml`), which other repositories and outside users run from `ultralytics/actions@main`. Inputs, their defaults, CLI names and env variables are a public interface: keep them stable.
- **The Ultralytics GitHub App** (`ultralytics/automations`, redeployed by `publish.yml`'s `deploy-actions` job), which handles every PR, new issue and new discussion in all other `ultralytics` repositories, and fork PRs here. It also runs `actions/dispatch_actions.py`, which has no caller in this repository, for `@ultralytics/run-*` PR comments.
  - It ignores `action.yml`, its inputs and its `if:` gates, so input semantics belong in the CLIs. It uses the package defaults plus Swift and Dart, with a few per-repository `INPUTS_*` and `HEADER` exceptions.
  - It also imports functions from this package, private ones included. Before you rename, delete or change the signature of one, search `ultralytics/automations` for it. If both repositories must change, say so in both PRs, so that they merge together.
  - It has 300 seconds per event, so a slower model or service tier, or one more sequential model call, can cut a review off.
- **The PyPI package**, whose newest release the release workflows of other repositories install for `version_utils.py` and `summarize_release.py`. They get a change only after a version bump is published.

## Releases

- Bump `__version__` in `actions/__init__.py` when package behavior changes, not for `action.yml` alone. Use `MAJOR.MINOR.PATCH` without suffixes, and raise only the patch number unless a maintainer asks for more, because the merge publishes to PyPI at once and that cannot be undone.
- `publish.yml`'s `check` job runs only for the account it names. A bump merged by another account is skipped without an error and ships with that account's next push to `main`, unless `main` is by then more than two patch versions ahead of PyPI. That account must then run `publish.yml` by hand with `pypi` checked.
- That job uses the `ultralytics-actions` already on PyPI, so a change to `version_utils.py` or `summarize_release.py` affects only the release after the one that ships it.

## Verifying a change

- `INPUTS_PRETTIER=false INPUTS_SPELLING=false ultralytics-actions-format` is the bot's exact Ruff and docstring pass.
- `format.yml` runs `@main` and is active only in this repository, as the live test of `action.yml`. A PR's own `action.yml` edits therefore do not run on it. To test them live, open a throwaway PR whose `format.yml` uses `ultralytics/actions@<commit SHA>` and close it unmerged. The sub-actions it calls still come from `@main`.
- The prompts serve every repository and outside users, so do not add a rule for a single case. Before changing their wording, run the old and new prompt several times on past PRs or issues that show the problem and on controls that should not change. Plausible rewordings have often changed nothing.

## Conventions

- Keep Python 3.8 compatibility, which CI tests. Ruff misses newer standard library methods such as `str.removesuffix`.
- Call model providers with plain `requests`, never their SDKs: every consumer installs this package on each run, and most need one provider or none.
- `ultralytics/actions/*@main`, Biome and lychee are unpinned on purpose, so that fixes reach every consumer. Do not pin them or report them in a review. Prettier is pinned because new releases have corrupted Jinja templates and list indentation in Markdown. Before changing `PRETTIER_VERSION`, format the `ultralytics/ultralytics` docs several times and check that the templates still parse and that later passes change nothing.
- Tests never reach the network and leave the working tree untouched.
- `ultralytics-actions-headers` adds license headers automatically; do not add or revert them by hand.
- Commits and PRs use plain git identity: no AI attribution, co-author lines or generated-with footers.

## Pitfalls

- **Partial GitHub data looks complete.** Lists default to 30 items per page, recursive trees can return `truncated: true`, and `Action.paginate` returns the pages it has when a request fails, unless you pass `hard=True`. Rule this out before reading a missing item as "none", "passed" or "deleted".
- `Action` retries connection failures on every method, but 5xx responses only on `GET`, `PUT` and `DELETE`, because a repeated `POST` can post twice. The caller must handle a failed `POST` or `PATCH`.
- Diffs, file reads and searches use the run's Git clone (`Action.git`), so every workflow or event that needs a diff must run in one.
- Most configuration env vars (API keys, models, feature switches such as `REVIEW`, `HEADER`) are read into module constants at import. Setting `os.environ` later has no effect; patch the module attribute, such as `patch("actions.first_interaction.AUTO_PR_REVIEW", False)`.
- For a non-member, an `Alert` label from the model, in repositories that have that label, rewrites the title and body, locks the item and closes issues and discussions (`apply_and_check_labels`); `BLOCK_USER=true` also blocks the account org-wide. A prompt change that makes `Alert` more likely hides real users' posts.
