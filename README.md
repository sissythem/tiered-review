<div align="center">

# tiered-review

**AI pull-request reviews that spend effort in proportion to risk.**

A calibrated classifier triages every pull request, Claude Code reviews it at the depth it needs,<br/>
and deterministic code decides what gets posted, approved and merged.

[![CI](https://github.com/sissythem/tiered-review/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sissythem/tiered-review/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/sissythem/tiered-review)](https://github.com/sissythem/tiered-review/releases)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)
[![Python 3.14+](https://img.shields.io/badge/python-3.14+-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with pyright](https://microsoft.github.io/pyright/img/pyright_badge.svg)](https://microsoft.github.io/pyright/)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](https://pre-commit.com/)
[![Conventional Commits](https://img.shields.io/badge/Conventional%20Commits-1.0.0-yellow.svg)](https://www.conventionalcommits.org)

</div>

---

## Why

A typo fix and a change to the deployment pipeline carry very different risk. Most AI reviewers spend the same effort on both, and humans still end up reviewing both. `tiered-review` splits pull requests into two tiers:

- **Simple** pull requests get a fast, focused review. If it finds nothing blocking, the bot approves and can merge them, so nobody spends time on them.
- **Complex** pull requests get an advanced model, more review dimensions and a verification pass. The bot can approve them, but never merges them: the author decides whether to ask a human.

Whenever anything is uncertain (the classifier is unsure, a risky file changed, the review failed), the pull request takes the careful path.

```mermaid
flowchart LR
  A[Pull request] --> B{Bot, draft or<br/>skip label?}
  B -- yes --> Z[Skip]
  B -- no --> C[Triage<br/>policy + gates + classifier]
  C --> D{Tier}
  D -- simple --> S[Fast review]
  D -- complex --> X[Deep review<br/>+ verifier]
  S --> P{Blocking findings?}
  X --> Q{Blocking findings?}
  P -- no --> SA[Approve + auto-merge]
  Q -- no --> CA[Approve, author merges]
  P -- yes --> F[Post findings, block merge]
  Q -- yes --> F
```

## How it works

A run is three GitHub Actions jobs. Each one holds only the credentials it needs, and they pass typed JSON records between them.

### 1. Triage: decide the tier

Triage runs no model that writes text. It combines rules the pull request cannot argue with and a classifier that answers in probabilities:

- **Path policy.** Changes to CI config, Dockerfiles, infrastructure, auth or secrets code, migrations, dependency manifests or CODEOWNERS always make a pull request complex. Repositories can add rules but never remove the defaults.
- **Gates.** Unresolved human review threads and failed checks rule out the simple tier.
- **Size.** Pull requests over a line cap (200 by default, lockfiles excluded) are complex.
- **Classifier.** A compact, byte-budgeted description of the pull request goes to [Jev](https://docs.typesafe.ai), a *System One* model that returns a calibrated probability for every option of five typed questions: review effort, risk, review status, "safe to merge unread", and "does this text address an AI reviewer?". Lockfile diffs are summarised as package version changes, so routine bumps don't read as risky.

A pull request is **simple** only when every rule passes and the classifier is confident (light effort, low risk and safe lane each at or above 0.8 by default). A classifier outage makes it complex, never simple, and the walkthrough lists every reason.

### 2. Review: Claude Code with one subagent per dimension

The review job checks out the pull request and runs Claude Code headless with the [plugin in this repository](plugin/README.md). The orchestrator command starts one read-only subagent per dimension in parallel:

| Dimension | Looks for | Tier |
|---|---|---|
| Intent | behaviour the diff changes that the description doesn't mention, or vice versa | both |
| Correctness | logic errors, edge cases, failure paths | both |
| Tests | tests that can't fail, missing tests for changed rules, duplicates | both |
| Standards | comments, docs, typing, per-language standards (Python, Go, TypeScript) | both |
| Design | over-engineering, unclear responsibilities, options nobody uses | both |
| Retries | what happens when background work runs twice or dies halfway | when relevant |
| Architecture | fit with the wider system and its consumers | complex |
| Coherence | a second way of doing something the codebase already does | complex (lighter on simple) |

On the complex tier a **verifier** re-checks every finding against the code and drops false positives. Each subagent sees the diff and its rubric, not the author's description (only intent does), so it judges the code rather than the claims about it.

Before any model sees the code, gitleaks scans the new commits. A hit skips the AI review and leaves the pull request to a human.

### 3. Post: deterministic publishing

The model only *proposes* findings. Code decides everything that follows:

1. **Validate.** Findings must point at lines in the diff. Duplicates are merged, the list is capped (never dropping a blocking finding), and anything shaped like a credential is redacted.
2. **Decide.** Blocking findings make the check fail. If the review failed, secrets were found, prompt injection is suspected or a human thread is open, the check is neutral and there is no approval. Otherwise the bot approves, and on the simple tier enables auto-merge.
3. **Publish.** Earlier bot approvals are dismissed first. Then the bot updates one sticky walkthrough comment, posts inline comments with suggested changes, publishes the check run, and approves or merges with the head commit pinned.

### Incremental reviews

Like a human reviewer, the bot doesn't start over on every push:

- **Rebase with an unchanged diff** (same `git patch-id`): the earlier approval carries over without calling the model.
- **New commits on top of a reviewed head:** only the new range is reviewed.
- **History rewritten:** full review.

The previous review state lives in a hidden marker in the walkthrough comment. Before honouring it, the post job checks that the bot itself wrote it, so a pasted, forged marker can never produce an approval.

### Rolling it out

The mode in `.github/tiered-review.yml` controls how far the bot may act, so you can build trust gradually:

| Mode | Posts the walkthrough and findings | Approves | Auto-merges simple pull requests |
|---|---|---|---|
| `shadow` | no (job summary only) | no | no |
| `comment` | yes | no | no |
| `approve` | yes | yes | no |
| `automerge` | yes | yes | yes |

From `comment` up, the bot also labels each pull request `tier:simple` or `tier:complex`.

Maintainers can also steer it from a pull request comment: `@tiered-review review`, `full review`, `pause`, `resume` or `help`.

## What a run looks like

The walkthrough comment for a pull request that touches CI config, shortened from the [golden test file](tests/render/golden/walkthrough.md):

```markdown
### tiered-review

**Complex** · reviewed by claude-sonnet-5-5 · 1 blocking, 1 suggestion, 1 nit

#### Why this tier

- .github/ci.yml touches CI

#### Findings

Blocking:

- src/app.py:12 Count is off by one
```

The findings also appear as inline comments on the diff. The check run concludes `failure`, so the pull request can't merge until the finding is fixed.

## Quick start

1. Create a GitHub App for the bot identity and add two API keys (OpenRouter for Jev, Anthropic for Claude) as repository secrets.
2. Add a caller workflow:

   ```yaml
   on:
     pull_request:
       types: [opened, synchronize, reopened, ready_for_review]
     issue_comment:
       types: [created]

   jobs:
     tiered-review:
       uses: sissythem/tiered-review/.github/workflows/review.yml@<commit-sha> # v0.1.6
       secrets:
         openrouter-api-key: ${{ secrets.TIERED_REVIEW_OPENROUTER_API_KEY }}
         anthropic-api-key: ${{ secrets.TIERED_REVIEW_ANTHROPIC_API_KEY }}
         app-id: ${{ secrets.TIERED_REVIEW_APP_ID }}
         app-private-key: ${{ secrets.TIERED_REVIEW_APP_PRIVATE_KEY }}
   ```

3. Add `.github/tiered-review.yml` with `version: 1` and `mode: shadow`, and raise the mode as the results earn trust.

The full walkthrough, including permissions and optional repository settings, is in [setup](docs/setup.md). Every config field is in [configuration](docs/configuration.md).

### Other ways to use it

- **Locally in Claude Code:** `/plugin marketplace add sissythem/tiered-review`, then `/tiered-review:review-pr <base> <head> simple` runs the same review before you push.
- **As a container:** each release publishes `ghcr.io/sissythem/tiered-review` with the CLI, the Claude Code CLI, gitleaks and the plugin, plus an SBOM and a build-provenance attestation. See [container](docs/container.md).
- **From the command line:** `tiered-review check-config --path src/auth/login.py` validates a config and shows which paths rule out the simple tier. `tiered-review benchmark benchmarks/sample.jsonl` measures how often triage calls a complex pull request simple. See [benchmarks](benchmarks/README.md).

## Security

An AI that can approve and merge is an attack surface, so the design assumes the pull request is hostile:

- **The model holds no power.** It returns findings, never decisions. It has no GitHub token, and the job that runs it can't write to the repository.
- **The agent is boxed in.** It gets read-only tools limited to the checkout, explicit denials for `/proc`, the home directory and environment dumps, a throwaway `HOME`, and a minimal environment.
- **Prompt injection is checked twice.** A deterministic scan looks for instruction overrides, role hijacks, reviewer directives and hidden Unicode in the title, description and added lines, and the classifier answers its own injection question. Either one withholds approval.
- **Output is scrubbed.** Credential-shaped strings are redacted before anything is posted, and a suggestion containing one is withheld entirely.
- **The pull request can't loosen its own rules.** Config is read from the base branch, risky paths can never be simple, complex pull requests are never auto-merged, and pull requests from forks are not run.

[Security](docs/security.md) covers the threat model, including what is *not* defended.

## Architecture

The Python package follows a ports-and-adapters layout, with the boundaries enforced by import-linter:

```
src/tiered_review/
  core/        domain models and pure decisions: policy, gates, tier, findings, decide, incremental
  adapters/    GitHub (REST + GraphQL), System One, Claude Code, gitleaks, git: implement core protocols
  render/      walkthrough comment, inline comments, state marker (pure)
  factories.py composition root
  cli.py       triage | review | post | command | check-config | schema | benchmark
plugin/        Claude Code plugin: review agents, rubrics, language standards, orchestrator command
```

- **Pure core.** `core` performs no I/O. Each external dependency is a single-method `Protocol`, and adapters translate library errors into the project's own.
- **Tests use fakes, not mocks.** Pyright checks that each fake conforms to its protocol, HTTP adapters run against `httpx.MockTransport`, and decisions are tested with tables of cases, at about 99% branch coverage.
- **Strict tooling.** Strict pyright, Ruff with a broad rule set, actionlint, zizmor and gitleaks run in CI, and actions are pinned by commit SHA.

More in [architecture](docs/architecture.md).

## Development

Needs [uv](https://docs.astral.sh/uv/) and Python 3.14.

```bash
uv sync
uv run pytest --cov
uvx pre-commit install
```

[CONTRIBUTING.md](CONTRIBUTING.md) lists the checks every change must pass, and the [roadmap](docs/roadmap.md) shows how the project was built, one small pull request at a time.

## Licence

[MIT](LICENSE)
