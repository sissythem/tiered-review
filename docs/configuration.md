# Configuration

A repository configures tiered-review in `.github/tiered-review.yml`. The file is read from the pull request's **base** branch, so a pull request cannot loosen its own review; a change to the file takes effect once it is merged. Without the file, every default below applies. Back to the [README](../README.md).

Every field is optional. Unknown keys are rejected, so a typo fails loudly instead of being ignored.

```yaml
# Schema version of this file. Only 1 exists.
version: 1

# How far the tool may act. Each mode includes everything before it:
#   shadow    - triage and the would-be outcome go to the job summary and artefact only
#   comment   - also posts the walkthrough and findings on the pull request
#   approve   - may also approve
#   automerge - may also enable auto-merge on simple pull requests
mode: shadow

# Background on the repository, given to the reviewers (at most 4000 characters).
context: |
  Payments service. Anything under src/ledger moves money.

# Paths that rule out the simple tier. These rules are added to the built-in
# ones (CI config, code owners, containers, infrastructure, auth, migrations,
# dependencies),
# which cannot be removed. Patterns are globs matched against the whole path.
policy:
  rules:
    - reason: ledger code
      patterns: ["src/ledger/**"]

# Conditions that keep a pull request off the simple tier.
gates:
  draft: true                 # drafts are complex
  unresolved_threads: human   # human, all or none: which unresolved threads count
  failed_checks: true         # a failed, cancelled or timed-out check makes it complex

# The simple tier needs the classifier at or above `threshold` on light effort,
# low risk and safe lane, and at most `max_changed_lines` (lockfiles excluded).
tier:
  threshold: 0.8
  max_changed_lines: 200

# Claude models for each tier. On the complex tier the verifier agent runs on the
# complex model too.
models:
  simple: claude-sonnet-5-5
  complex: claude-opus-5-5
```

## Labels

From `comment` mode up, every run labels the pull request `tier:simple` or `tier:complex` and removes the other, so the label follows the tier after each push. The label appears right after triage, before the review finishes, and post confirms it. The bot owns these two; skipped pull requests keep whatever they had. They are separate from `tiered-review:complex`, which a human adds to force the complex tier and which the bot never sets.

## Checking a file

```sh
uv run tiered-review check-config                     # validates .github/tiered-review.yml
uv run tiered-review check-config --path src/ledger/a.py --path README.md
```

`check-config` prints the effective configuration with the defaults filled in, and for each `--path` the rule that disqualifies it or `simple-eligible`. It exits 1 with the problem on stderr when the file is invalid.

Editors that understand JSON Schema can validate the file against [`schema/tiered-review.schema.json`](../schema/tiered-review.schema.json).

## Environment

The workflow sets these for the CLI (`src/tiered_review/settings.py`). Set them yourself to run a command locally.

| Variable | Used by | Default |
|---|---|---|
| `TIERED_REVIEW_GITHUB_TOKEN` | `triage`, `post`, `benchmark` | required |
| `TIERED_REVIEW_GITHUB_API_URL` | `triage`, `post`, `benchmark` | `https://api.github.com` |
| `TIERED_REVIEW_GITHUB_APP_LOGIN` | `post`: the token's own login, such as `my-app[bot]` | required |
| `TIERED_REVIEW_CLASSIFIER_API_KEY` | `triage`, `benchmark` | required |
| `TIERED_REVIEW_CLASSIFIER_BASE_URL` | `triage`, `benchmark` | `https://openrouter.ai/api/v1` |
| `TIERED_REVIEW_CLASSIFIER_MODEL` | `triage`, `benchmark` | `~typesafe/jev-latest` |
| `TIERED_REVIEW_CLASSIFIER_TIMEOUT` | `triage`, `benchmark`: seconds per request | `30` |
| `TIERED_REVIEW_REVIEWER_PLUGIN_DIR` | `review`: the `plugin/` directory | required |
| `TIERED_REVIEW_REVIEWER_CLAUDE_BIN` | `review` | `claude` |
| `TIERED_REVIEW_REVIEWER_GITLEAKS_BIN` | `review` | `gitleaks` |
| `TIERED_REVIEW_REVIEWER_SIMPLE_MAX_TURNS`, `..._COMPLEX_MAX_TURNS` | `review` | `20`, `60` |
| `TIERED_REVIEW_REVIEWER_TIMEOUT_SECONDS` | `review`: the whole run | `1800` |
| `ANTHROPIC_API_KEY` | `review`, passed to Claude Code | required |
| `TIERED_REVIEW_LOG_FORMAT` | `triage`, `review`, `post`, `benchmark` | `text` (or `json`) |
