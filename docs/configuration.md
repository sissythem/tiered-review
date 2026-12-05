# Configuration

A repository configures tiered-review in `.github/tiered-review.yml`. The file is read from the pull request's **base** branch, so a pull request cannot loosen its own review; a change to the file takes effect once it is merged. Without the file, every default below applies.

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
# ones (CI config, containers, infrastructure, auth, migrations, dependencies),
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

# Claude models for each kind of review.
models:
  simple: claude-sonnet-5-5
  complex: claude-opus-5-5
  verifier: claude-haiku-5-5
```

## Checking a file

```sh
uv run tiered-review check-config                     # validates .github/tiered-review.yml
uv run tiered-review check-config --path src/ledger/a.py --path README.md
```

`check-config` prints the effective configuration with the defaults filled in, and for each `--path` the rule that disqualifies it or `simple-eligible`. It exits 1 with the problem on stderr when the file is invalid.

Editors that understand JSON Schema can validate the file against [`schema/tiered-review.schema.json`](../schema/tiered-review.schema.json).
