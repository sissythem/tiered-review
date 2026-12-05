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
  A[Pull request] --> B{Bot or draft?}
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

- **Triage** asks a [System One](https://docs.typesafe.ai) classifier (Jev) typed questions about the pull request and gets back calibrated probabilities, not free text. The tier is decided in code: a pull request is simple only if the classifier is confident *and* no risky path changed *and* it is small. Anything uncertain is complex.
- **Review** runs Claude Code with focused subagents (intent, correctness, tests, standards, design and more). They read the repository, not only the diff.
- **Posting** is deterministic code, not the model: it validates findings, writes a walkthrough comment and inline comments, and decides whether to approve.

## Quick start

1. Create a GitHub App, install it on the repository and store its ID and private key as secrets.
2. Store an OpenRouter key and an Anthropic key as secrets, ideally dedicated keys with spend limits.
3. Add a workflow that calls [`review.yml`](.github/workflows/review.yml) on `pull_request`, and a `.github/tiered-review.yml` with `mode: shadow`.
4. Raise the mode as the results earn trust: `shadow`, `comment`, `approve`, `automerge`.

[Setup](docs/setup.md) walks through each step, with the workflow to copy.

## Status

Early development. See the [roadmap](docs/roadmap.md).

What the tool defends against, and what it does not: [security](docs/security.md).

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
