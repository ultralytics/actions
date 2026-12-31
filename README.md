<a href="https://www.ultralytics.com"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/logo/Ultralytics_Logotype_Original.svg" width="320" alt="Ultralytics logo"></a>

[English](README.md) | [简体中文](README.zh-CN.md)

# 🚀 Ultralytics Actions

Welcome to [Ultralytics Actions](https://github.com/ultralytics/actions) - a collection of GitHub Actions for automating code quality, PR management, and CI/CD workflows across Ultralytics projects.

[![GitHub Actions Marketplace](https://img.shields.io/badge/Marketplace-Ultralytics_Actions-blue?style=flat&logo=github)](https://github.com/marketplace/actions/ultralytics-actions)

[![Actions CI](https://github.com/ultralytics/actions/actions/workflows/ci.yml/badge.svg)](https://github.com/ultralytics/actions/actions/workflows/ci.yml)
[![Ultralytics Actions](https://github.com/ultralytics/actions/actions/workflows/format.yml/badge.svg)](https://github.com/ultralytics/actions/actions/workflows/format.yml)
[![codecov](https://codecov.io/github/ultralytics/actions/branch/main/graph/badge.svg)](https://app.codecov.io/github/ultralytics/actions)

[![Ultralytics Discord](https://img.shields.io/discord/1089800235347353640?logo=discord&logoColor=white&label=Discord&color=blue)](https://discord.com/invite/ultralytics)
[![Ultralytics Forums](https://img.shields.io/discourse/users?server=https%3A%2F%2Fcommunity.ultralytics.com&logo=discourse&label=Forums&color=blue)](https://community.ultralytics.com)
[![Ultralytics Reddit](https://img.shields.io/reddit/subreddit-subscribers/ultralytics?style=flat&logo=reddit&logoColor=white&label=Reddit&color=blue)](https://reddit.com/r/ultralytics)

<div align="center">
  <br>
  <a href="https://www.ultralytics.com/actions">
    <img src="https://cdn.ul.run/i/aea09c03d3c78839ecd9c0d7d9006842.avif" width="100%" alt="Ultralytics Actions">
  </a>
  <br>
</div>

## 📦 Repository Contents

This repository provides three main components:

1. **[Ultralytics Actions](#ultralytics-actions-main-action)** - Main GitHub Action for AI-powered code formatting, PR summaries, and auto-labeling
2. **[Standalone Actions](#standalone-actions)** - Reusable composite actions for common CI/CD tasks
3. **[Python Package](#python-package)** - `ultralytics-actions` package for programmatic use

## Ultralytics Actions (Main Action)

AI-powered formatting, labeling, and PR summaries for Python, JavaScript/TypeScript, Swift, Dart, and web/docs files.

### 📄 Features

- **Python Code:** Formatted using [Ruff](https://github.com/astral-sh/ruff), an extremely fast Python linter and formatter
- **Python Docstrings:** Google-style formatting enforced with Ultralytics Python docstring formatter (optional)
- **JavaScript/TypeScript:** Formatted with [Biome](https://biomejs.dev/), an extremely fast formatter for JS, TS, JSX, TSX, and JSON (optional, auto-detected via `biome.json` or `biome.jsonc`)
- **Web and Docs Files:** Styled with [Prettier](https://github.com/prettier/prettier) for JS, TS, CSS, HTML, JSON, YAML, and Markdown; shell scripts with [shfmt](https://github.com/mvdan/sh)
- **Swift Code:** Formatted with [`swift-format`](https://github.com/swiftlang/swift-format) _(requires `macos-latest` runner)_
- **Dart Code:** Formatted with [`dart format`](https://dart.dev/tools/dart-format) for Dart and Flutter projects
- **Spell Check:** Common misspellings caught using [codespell](https://github.com/codespell-project/codespell)
- **Broken Links Check:** Broken links identified using [Lychee](https://github.com/lycheeverse/lychee)
- **PR Summary:** Concise Pull Request summaries generated using AI
- **PR Review:** AI-powered code reviews identify critical bugs, security issues, and quality concerns with suggested fixes
- **Auto-labeling:** Applies relevant labels to issues, PRs, and discussions via AI

### 🤖 Supported AI Providers

Choose between [OpenAI](https://developers.openai.com/), [Anthropic](https://www.anthropic.com/), [Google Gemini](https://ai.google.dev/gemini-api/docs/models), or any OpenAI-compatible provider for AI-powered features:

| Provider  | Default Model      | Default PR Review Model | API Key             |
| --------- | ------------------ | ----------------------- | ------------------- |
| OpenAI    | `gpt-6-luna`       | `gpt-6-luna`            | `openai_api_key`    |
| Anthropic | `claude-haiku-5-5` | `claude-haiku-5-5`      | `anthropic_api_key` |
| Gemini    | `gemini-helium`    | `gemini-helium`         | `gemini_api_key`    |

The provider is auto-detected based on which API key you provide. Override with the `model` input, or use `review_model` to override PR review only (for example `claude-opus-5-6` or `gemini-4-neon`).

#### OpenAI-Compatible Endpoints

Point `openai_base_url` at any OpenAI-compatible Chat Completions endpoint alongside `openai_api_key` and `model` (and optional `review_model`):

| Provider                                                         | `openai_base_url`                                        | Example `model`     | Example `review_model`      |
| ---------------------------------------------------------------- | -------------------------------------------------------- | ------------------- | --------------------------- |
| [DeepSeek](https://api-docs.deepseek.com/)                       | `https://api.deepseek.com/v1`                            | `deepseek-flash`    | `deepseek-v4-pro`           |
| [Kimi](https://platform.kimi.ai/docs/overview)                   | `https://api.moonshot.ai/v1`                             | `kimi-k3.2-flash`   | `kimi-k3.1-pro`             |
| [Z.ai](https://docs.z.ai/guides/overview/pricing)                | `https://api.z.ai/api/paas/v4`                           | `glm-5.3-flash`     | `glm-5.4`                   |
| [Qwen](https://www.alibabacloud.com/help/en/model-studio/models) | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` | `qwen4-35b-a3b`     | `qwen4-max`                 |
| [Xiaomi](https://mimo.mi.com/docs/pricing)                       | `https://api.xiaomimimo.com/v1`                          | `mimo-v2.6-flash`   | `mimo-v2.6-pro`             |
| [OpenRouter](https://openrouter.ai/)                             | `https://openrouter.ai/api/v1`                           | `openai/gpt-6-luna` | `anthropic/claude-opus-5-6` |

```yaml
- uses: ultralytics/actions@main
  with:
    token: ${{ secrets.GITHUB_TOKEN }}
    summary: true
    labels: true
    openai_api_key: ${{ secrets.DEEPSEEK_API_KEY }}
    openai_base_url: https://api.deepseek.com/v1
    model: deepseek-flash
    review_model: deepseek-v4-pro
```

### 🛠️ How It Works

Triggers on GitHub events to streamline workflows:

- **Pull Requests:** Ensures formatting standards, generates summaries, provides AI reviews, and applies labels
- **Issues:** Automatically applies relevant labels using AI
- **Discussions:** Automatically applies relevant labels using AI

### 🔧 Setup

Create `.github/workflows/ultralytics-actions.yml`:

```yaml
# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

# Ultralytics Actions https://github.com/ultralytics/actions
# This workflow formats code and documentation in PRs to Ultralytics standards

name: Ultralytics Actions

on:
  issues:
    types: [opened]
  discussion:
    types: [created]
  pull_request:
    branches: [main]
    types: [opened, closed, synchronize, review_requested]

permissions:
  checks: read # Review CI results and failure annotations
  statuses: read # Review commit statuses
  contents: write # Modify code in PRs
  pull-requests: write # Add comments and labels to PRs
  issues: write # Add comments and labels to issues
  discussions: write # Add labels to discussions

jobs:
  actions:
    runs-on: ubuntu-latest
    steps:
      - name: Run Ultralytics Actions
        uses: ultralytics/actions@main
        with:
          token: ${{ secrets.GITHUB_TOKEN }} # Auto-generated token
          labels: true # Auto-label issues/PRs using AI
          python: true # Format Python with Ruff
          # python-version: "3.14" # Optional: set up a specific Python version (default: runner Python)
          python_docstrings: true # Format Python docstrings (default: true)
          biome: true # Format JS/TS with Biome (auto-detected via biome.json or biome.jsonc)
          prettier: true # Format YAML, JSON, Markdown, CSS
          swift: false # Format Swift (requires macos-latest)
          dart: false # Format Dart/Flutter
          spelling: true # Check spelling with codespell
          links: true # Check broken links with Lychee
          summary: true # Generate AI-powered PR summaries
          # AI API keys - provide OpenAI, Anthropic, OR Google Gemini (model auto-detected from key)
          openai_api_key: ${{ secrets.OPENAI_API_KEY }}
          # anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}
          # gemini_api_key: ${{ secrets.GEMINI_API_KEY }}
          # openai_base_url: https://api.deepseek.com/v1  # Optional: OpenAI-compatible endpoint
          # model: gpt-6-luna  # Optional: set model explicitly
          # review_model: gemini-4-neon  # Optional: override PR review model
          brave_api_key: ${{ secrets.BRAVE_API_KEY }} # Used for broken link resolution
```

## Standalone Actions

Reusable composite actions for common CI/CD tasks. Each can be used independently in your workflows.

### 1. Retry Action

Retry failed commands with exponential backoff and jitter.

```yaml
- uses: ultralytics/actions/retry@main
  with:
    run: npm install
    retries: 3
    timeout_minutes: 5
```

[**📖 Full Documentation →**](retry/README.md)

### 2. Cleanup Disk Action

Free up disk space on GitHub runners by removing unnecessary packages and files.

```yaml
- uses: ultralytics/actions/cleanup-disk@main
```

[**📖 Full Documentation →**](cleanup-disk/README.md)

### 3. GitHub Report Action

Summarize open PRs and failed default-branch GitHub Actions across organization repositories.

```yaml
- uses: ultralytics/actions/github-report@main
  with:
    token: ${{ secrets.GITHUB_TOKEN }}
    org: ultralytics # Optional: defaults to ultralytics
    visibility: all # Optional: public, private, internal, all, or comma-separated
    auto_merge_actions_prs: true # Optional: auto-merge eligible GitHub Actions update PRs and Dependabot PRs labeled automerge
```

[**📖 Full Documentation →**](github-report/README.md)

### 4. Dependabot Action

Update GitHub Actions versions across organization repositories with cached release resolution.

```yaml
- uses: ultralytics/actions/dependabot@main
  with:
    token: ${{ secrets.GITHUB_TOKEN }}
```

[**📖 Full Documentation →**](dependabot/README.md)

### 5. CLA Action

Check every pull request commit author against the central Ultralytics CLA signature ledger.

```yaml
- uses: ultralytics/actions/cla@main
  with:
    github-token: ${{ secrets.GITHUB_TOKEN }}
    cla-token: ${{ secrets._GITHUB_TOKEN }}
```

[**📖 Full Documentation →**](cla/README.md)

### 6. Setup uv Action

Use the official uv setup action with Ultralytics defaults: the latest uv with a fallback, and an activated venv on the newest preinstalled runner Python.

```yaml
- uses: ultralytics/actions/setup-uv@main
```

[**📖 Full Documentation →**](setup-uv/README.md)

### 7. Failure Alert Action

Post a Slack alert for a failed workflow run with an AI triage of the failed job logs: a Bug, Transient or Unclear verdict with the decisive error and its likely cause.

```yaml
- uses: ultralytics/actions/failure-alert@main
  with:
    slack_webhook: ${{ secrets.SLACK_WEBHOOK_URL }}
    openai_api_key: ${{ secrets.OPENAI_API_KEY }}
```

[**📖 Full Documentation →**](failure-alert/README.md)

## Python Package

Install the `ultralytics-actions` package for programmatic access to action utilities, including all [requirements](https://github.com/ultralytics/actions/blob/main/pyproject.toml), in a [**Python>=3.8**](https://www.python.org/) environment.

[![PyPI - Version](https://img.shields.io/pypi/v/ultralytics-actions?logo=pypi&logoColor=white)](https://pypi.org/project/ultralytics-actions/) [![Ultralytics Downloads](https://static.pepy.tech/badge/ultralytics-actions)](https://clickpy.clickhouse.com/dashboard/ultralytics-actions) [![PyPI - Python Version](https://img.shields.io/pypi/pyversions/ultralytics-actions?logo=python&logoColor=gold)](https://pypi.org/project/ultralytics-actions/)

```bash
uv pip install ultralytics-actions
```

**Available Modules:**

- `actions.review_pr` - AI-powered PR review
- `actions.summarize_pr` - Generate PR summaries
- `actions.github_report` - Generate GitHub organization reports
- `actions.failure_alert` - Slack alerts with AI triage of failed workflow runs
- `actions.first_interaction` - Welcome message for new contributors
- And more in `actions/` directory

## 💡 Contribute

Ultralytics thrives on community collaboration, and we deeply value your contributions! Please see our [Contributing Guide](https://docs.ultralytics.com/help/contributing) for details on how you can get involved. We also encourage you to share your feedback through our [Survey](https://www.ultralytics.com/survey?utm_source=github&utm_medium=social&utm_campaign=Survey). A huge thank you 🙏 to all our contributors!

[![Ultralytics open-source contributors](https://raw.githubusercontent.com/ultralytics/assets/main/im/image-contributors.png)](https://github.com/ultralytics/ultralytics/graphs/contributors)

## 📄 License

Ultralytics offers two licensing options:

- **AGPL-3.0 License**: An [OSI-approved](https://opensource.org/license/agpl-3.0) open-source license ideal for students, researchers, and enthusiasts who value open collaboration. See the [LICENSE](https://github.com/ultralytics/actions/blob/main/LICENSE) file for details.
- **Enterprise License**: Designed for commercial use, this license allows integrating Ultralytics software and AI models into commercial products without AGPL-3.0's open-source requirements. For enterprise solutions, contact [Ultralytics Licensing](https://www.ultralytics.com/license).

## 📫 Contact

For bug reports or feature suggestions related to Ultralytics Actions, please submit an issue via [GitHub Issues](https://github.com/ultralytics/actions/issues). Join our [Discord](https://discord.com/invite/ultralytics) community for discussions and support!

<br>
<div align="center">
  <a href="https://github.com/ultralytics"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-social-github.png" width="3%" alt="Ultralytics GitHub"></a>
  <img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-transparent.png" width="3%" alt="space">
  <a href="https://www.linkedin.com/company/ultralytics/"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-social-linkedin.png" width="3%" alt="Ultralytics LinkedIn"></a>
  <img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-transparent.png" width="3%" alt="space">
  <a href="https://twitter.com/ultralytics"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-social-twitter.png" width="3%" alt="Ultralytics Twitter"></a>
  <img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-transparent.png" width="3%" alt="space">
  <a href="https://www.youtube.com/ultralytics"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-social-youtube.png" width="3%" alt="Ultralytics YouTube"></a>
  <img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-transparent.png" width="3%" alt="space">
  <a href="https://www.tiktok.com/@ultralytics"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-social-tiktok.png" width="3%" alt="Ultralytics TikTok"></a>
  <img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-transparent.png" width="3%" alt="space">
  <a href="https://ultralytics.com/bilibili"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-social-bilibili.png" width="3%" alt="Ultralytics BiliBili"></a>
  <img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-transparent.png" width="3%" alt="space">
  <a href="https://discord.com/invite/ultralytics"><img src="https://raw.githubusercontent.com/ultralytics/assets/main/social/logo-social-discord.png" width="3%" alt="Ultralytics Discord"></a>
</div>
