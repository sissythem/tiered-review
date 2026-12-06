# Architecture

How a run is put together: the packages, the three jobs, the records they pass and the order in which decisions are made. Back to the [README](../README.md).

## Package layout

| Package | Holds | May do I/O |
|---|---|---|
| `tiered_review.core` | Frozen pydantic models, protocols, pure decisions, and the three services that orchestrate them | No |
| `tiered_review.render` | The walkthrough comment, inline comments and the hidden state marker | No |
| `tiered_review.adapters` | GitHub (`github/`), System One (`systemone.py`), Claude Code (`claude_code.py`), gitleaks (`secrets.py`), git (`git.py`), subprocesses and retries | Yes |
| `tiered_review.benchmark` | The triage benchmark: dataset, runner, report | Yes |
| `tiered_review.cli` | The `tiered-review` command (Typer) | Yes |
| `tiered_review.settings` | Environment settings, one class per area | Reads the environment |
| `tiered_review.factories` | The composition root: the one place that turns settings into connected adapters | Yes |
| `plugin/` | The Claude Code plugin: the `review-pr` command, one agent per review dimension, the verifier, rubrics and language standards | Run by Claude Code |

Each external dependency is a single-method `Protocol` in `core/protocols.py` (`PullRequestReader`, `Classifier`, `Reviewer`, `SecretScanner`, `CommentPublisher`, `CheckPublisher` and so on). Adapters implement them and turn library errors into `core/errors.py` errors. The services take protocols, so every flow runs against the in-memory fakes in `tests/fakes.py`.

import-linter enforces the boundaries (`pyproject.toml`, run as `uv run lint-imports`):

```toml
[[tool.importlinter.contracts]]
name = "The core depends on no adapter, CLI, composition root or HTTP library"
type = "forbidden"
source_modules = ["tiered_review.core"]
forbidden_modules = [
    "tiered_review.adapters", "tiered_review.cli", "tiered_review.settings",
    "tiered_review.factories", "tiered_review.observability",
    "httpx", "tenacity", "loguru",
]

[[tool.importlinter.contracts]]
name = "The renderers are pure: no adapter or HTTP library"
type = "forbidden"
source_modules = ["tiered_review.render"]
forbidden_modules = ["tiered_review.adapters", "httpx", "tenacity"]
```

`core/posting.py` imports `render` for the walkthrough and the marker; both packages are pure, so that dependency stays inside the I/O-free part.

## Three jobs

The reusable workflow [`review.yml`](../.github/workflows/review.yml) splits a run into three jobs, so the job that runs a model over the author's code never holds a token that can write. Each runs in the release's [container image](container.md), which carries the tool, Claude Code, gitleaks and the plugin, so no job installs anything.

| Job | Command | Holds | Checks out |
|---|---|---|---|
| Triage | `tiered-review triage` | `GITHUB_TOKEN` with `contents`, `pull-requests` and `checks` read; the OpenRouter key | Nothing |
| Review | `tiered-review review` | `GITHUB_TOKEN` with `contents: read` (not persisted, not passed to the agent); the Anthropic key | The pull request at the head triage read |
| Post | `tiered-review post` | The GitHub App token, minted in the job and scoped to the repository | Nothing |

Every job's `GITHUB_TOKEN` also has `packages: read`, only to pull the image while it is private.

Records move between jobs as artefacts: `tiered-review-triage` (`triage.json`) and `tiered-review-review` (`review.json`). Review runs only when triage did not skip. Post runs whenever triage succeeded, so a failed or skipped review still gets an outcome, but not when a newer push cancelled the run.

A small Label job (`tiered-review label`) runs beside Review: it mints an App token with only `pull-requests: write` and sets the tier label right after triage, and post sets it again at the end, so the job may fail without failing the run.

## Records

| Record | Module | Written by | Contents |
|---|---|---|---|
| `TriageRecord` | `core/triage.py` | Triage | The `PullRequestSnapshot` as read, the base-branch `RepoConfig`, and either a `SkipReason` or a `TriageResult` (tier, reasons, classifier verdict, disqualifiers, gate blockers, changed lines); the classifier error if it failed |
| `ReviewRecord` | `core/reviewing.py` | Review | The head reviewed and a `ReviewRun`: `completed` with a `ReviewReport`, `failed` with an error, `skipped_secrets` with the leaks, or `not_run`; files removed before the agent ran |
| `PostRecord` | `core/posting.py` | Post | Whether the head was stale, the `Outcome`, the walkthrough, the comment URL, kept and dropped findings, and what happened about merging. It feeds the step summary and is not passed on |

Each record validates its own invariants: a triage record is skipped or triaged, never both; a review record's fields match its run.

## Decision pipeline

1. **Policy** (`core/policy.py`). Changed paths matching a default or repository rule are disqualifiers. Repository rules add to the defaults.
2. **Gates** (`core/gates.py`). Drafts, unresolved threads and failed checks become gate blockers.
3. **Classifier** (`core/state.py`, `adapters/systemone.py`). The pull request is rendered as a compact state within a byte budget, and System One returns calibrated probabilities. An outage gives no verdict rather than failing the job.
4. **Tier** (`core/tier.py`, `decide_tier`). Simple only when the classifier clears the threshold on light effort, low risk and safe lane, nothing is disqualified or gated, the diff is within the size cap (lockfiles excluded) and there is no `tiered-review:complex` label. Every reason for complex is kept.
5. **Review** (`core/reviewing.py`, `adapters/claude_code.py`, `plugin/`). gitleaks scans the new commits first and a hit skips the review. Claude Code then runs `/tiered-review:review-pr` headless with read-only tools; the plugin picks the dimensions for the tier and, on complex, runs the verifier.
6. **Validate** (`core/findings.py`, `validate_findings`). Findings on files or lines GitHub cannot comment on are dropped, duplicates removed, and the rest capped at 30, most severe first. GitHub rejects a whole review over one misplaced comment.
7. **Decide** (`core/decide.py`, `decide`). Blocking findings fail the check. A failed or skipped review, a likely or unchecked injection (`core/injection.py`, or the classifier's answer), an unresolved thread the gate counts or a mode below `approve` make it neutral. Otherwise it succeeds and approves; auto-merge needs the simple tier and `automerge` mode.
8. **Publish** (`core/posting.py`, `adapters/github/writer.py`, `render/`). If the head has moved, nothing is written. Otherwise earlier approvals are dismissed and auto-merge withdrawn, then the walkthrough, the inline review and the check are written, and auto-merge is enabled when allowed. Shadow mode writes nothing and puts the would-be walkthrough in the step summary.

## Rate limits

The HTTP adapters retry a 429 up to four times, and a 503 like any other server error. Each wait is the longer of the jittered backoff and the server's `Retry-After` (seconds or an HTTP date), capped at 60 seconds; a `Retry-After` beyond the cap stops the retries at once rather than sleeping through the job. A 429 that outlasts the retries becomes `RateLimitedError`. For the classifier that means no verdict, so the pull request is complex with the reason "classifier rate-limited (OpenRouter)". Claude Code retries the Anthropic API itself, so a review that still ends on a 429 or 529 is not run again: it is recorded as failed, the check is neutral, and the walkthrough and check say to comment `@tiered-review review` to retry.

## A run

```mermaid
sequenceDiagram
  participant GH as GitHub
  participant T as Triage job
  participant S as System One
  participant R as Review job
  participant C as Claude Code
  participant P as Post job

  GH->>T: pull_request event
  T->>GH: snapshot, base-branch config
  T->>S: compact state
  S-->>T: probabilities
  Note over T: policy, gates, decide_tier
  T-->>R: triage.json
  R->>R: gitleaks scan, remove sensitive files
  R->>C: /tiered-review:review-pr base head tier
  C-->>R: findings JSON
  R-->>P: review.json
  P->>GH: fresh snapshot
  Note over P: validate, injection scan, decide
  P->>GH: dismiss approvals, walkthrough, inline review, check
  P->>GH: auto-merge (simple tier, automerge mode)
```
