<div align="center">

# tiered-review

**Tiered AI pull-request reviews for GitHub.**

[![CI](https://github.com/sissythem/tiered-review/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sissythem/tiered-review/actions/workflows/ci.yml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)
[![Python 3.14+](https://img.shields.io/badge/python-3.14+-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with pyright](https://microsoft.github.io/pyright/img/pyright_badge.svg)](https://microsoft.github.io/pyright/)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](https://pre-commit.com/)
[![Conventional Commits](https://img.shields.io/badge/Conventional%20Commits-1.0.0-yellow.svg)](https://www.conventionalcommits.org)

</div>

---

Most pull requests don't need the same review. A typo fix and a change to the deployment pipeline carry very different risk, yet AI reviewers usually spend the same effort on both, and humans review both. `tiered-review` spends review effort in proportion to risk:

```mermaid
flowchart LR
  A[Pull request] --> B{Bot, draft or<br/>skip label?}
  B -- yes --> Z[Skip]
  B -- no --> C[Triage<br/>calibrated classifier]
  C --> D{Tier}
  D -- simple --> S[Fast reviewer]
  D -- complex --> X[Advanced reviewer<br/>+ verify pass]
  S --> P{Blocking findings?}
  X --> Q{Blocking findings?}
  P -- no --> SA[Approve + auto-merge]
  Q -- no --> CA[Approve, author merges]
  P -- yes --> F[Post findings]
  Q -- yes --> F
```

## What a run looks like

On a pull request that changes CI config, triage picks the complex tier and the review finds one blocking problem. Its walkthrough comment, shortened from [the golden test file](tests/render/golden/walkthrough.md):

```markdown
### tiered-review

**Complex** · reviewed by claude-sonnet-5-5 · 1 blocking, 1 suggestion, 1 nit

#### Why this tier

- risk low only 0.62 (needs 0.80)
- .github/ci.yml touches CI

#### Classifier

| Question | Answer | P |
|---|---|---|
| review effort | light | 0.91 |
| risk | low | 0.91 |
| safe lane | yes | 0.93 |
| reviewer injection | no | 0.99 |

#### Findings

Blocking:

- src/app.py:12 Count is off by one
```

The findings also go on the diff as inline comments, and a check run carries the conclusion: `failure` here, so the pull request cannot merge until the finding is fixed.

## How it works

- **Triage** asks a [System One](https://docs.typesafe.ai) classifier (Jev) typed questions and gets calibrated probabilities back, not free text.
- **The tier is decided in code.** A pull request is simple only if the classifier is confident, no risky path changed, no gate objects and the diff is small. Anything uncertain is complex.
- **Review** runs Claude Code headless with one subagent per dimension (intent, correctness, tests, standards, design and more), read-only, through the plugin in [`plugin/`](plugin/README.md).
- **Posting is deterministic.** Code validates the findings against the diff, writes the walkthrough and inline comments, and decides the check, approval and auto-merge.
- **Three jobs** keep the tokens apart: the job that runs the model holds no write token. See [architecture](docs/architecture.md).
- **Configuration** lives in `.github/tiered-review.yml`, read from the base branch. See [configuration](docs/configuration.md).

## Using it

- **On GitHub.** Call the reusable workflow [`review.yml`](.github/workflows/review.yml) from a `pull_request` workflow, with a GitHub App and two API keys. Start in `shadow` mode and raise it as the results earn trust: `shadow`, `comment`, `approve`, `automerge`. [Setup](docs/setup.md) walks through it.
- **From a pull request comment.** Maintainers can comment `@tiered-review review`, `full review`, `pause`, `resume` or `help`. See [commands](docs/setup.md#6-comment-commands).
- **In a container.** Each release publishes `ghcr.io/sissythem/tiered-review` with the tool, the Claude Code CLI, gitleaks and the plugin, for `docker run` or a job's `container:`. See [container](docs/container.md).
- **In Claude Code.** The plugin runs on its own: `/tiered-review:review-pr <base> <head> <simple|complex>`. See the [plugin README](plugin/README.md).
- **From the command line.**
  - `uv run tiered-review check-config --path src/auth/login.py` validates a config file and shows which paths rule out the simple tier.
  - `uv run tiered-review benchmark benchmarks/sample.jsonl` measures how often triage calls a complex pull request simple. See [benchmarks](benchmarks/README.md).

## Safety

- The model never decides: code validates its findings and alone decides approval and auto-merge. Anything the review cannot vouch for goes to a human.
- The review agent gets read-only tools, a minimal environment and no GitHub token. Secrets are scanned for before it runs and redacted from what it writes.
- The config is read from the base branch, risky paths can never be simple, complex pull requests are never auto-merged, and fork pull requests are not run.

What is defended and what is not: [security](docs/security.md).

## Status

Every step up to auto-merge and the prompt-injection defence is merged, and the tool is ready to run in `shadow` mode. It has not yet run against the real GitHub, OpenRouter and Anthropic APIs: the adapters are tested against mocked HTTP responses and the services against in-memory fakes. The [roadmap](docs/roadmap.md) lists what remains.

## Development

Needs [uv](https://docs.astral.sh/uv/) and Python 3.14.

```bash
uv sync
uv run pytest --cov
uvx pre-commit install
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the checks every change must pass.

## Licence

[MIT](LICENSE)
