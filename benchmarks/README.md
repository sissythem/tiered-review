# Triage benchmark

Auto-merge is only safe if triage almost never calls a risky pull request simple. The benchmark
measures that on pull requests a human has already labelled.

## The number that matters

The **false-simple rate** is the share of pull requests triage called simple that a human labelled
complex. Each of those would get the light review and, with auto-merge on, could merge without a
person looking. Keep it at or very near zero before you turn auto-merge on.

The false-complex rate is the opposite mistake: a simple pull request sent down the complex path.
That costs money and reviewer time, but nothing unsafe merges.

## Labelling

One JSON object per line:

```json
{"repository": "owner/name", "number": 123, "label": "complex", "note": "changes token refresh"}
```

- `label` is `simple` or `complex`. Unknown keys are rejected, and each pull request may appear
  only once.
- Ask: "would I merge this after a glance, without running it?" If not, label it complex.
  Authentication, CI, migrations, concurrency and anything touching money or permissions are
  complex however small the diff is.
- Label before you run the benchmark, and never change a label after seeing what triage said.
- Write a `note`. It is printed beside every false simple, so you can judge the miss quickly.

## Running

The benchmark calls the real GitHub API and the real classifier, once per pull request.

```sh
export TIERED_REVIEW_GITHUB_TOKEN=...
export TIERED_REVIEW_CLASSIFIER_API_KEY=...
uv run tiered-review benchmark benchmarks/sample.jsonl --cost-per-call 0.002 --json report.json
```

- `--concurrency` (default 4) limits how many pull requests are triaged at once.
- `--max-false-simple 0.01` exits 1 when the rate is above 1%, so the benchmark can run as a gate.
- `--cost-per-call` is your classifier price per call. Without it, no cost is estimated.

Triage reads each repository's `.github/tiered-review.yml` at the pull request's base, and its
checks and review threads as they are now. A failed check on an old pull request therefore makes
it complex through the gates, as it would have at the time.

## Reading the report

- **Counts.** Labelled entries split into triaged, skipped (bot authors, drafts, the skip label)
  and errors. An error is a pull request that could not be read, such as a deleted one; it is
  counted and the run goes on. Many errors make the rates meaningless.
- **Confusion matrix.** Rows are triage's tier, columns the human label. The top-right cell is the
  false simples, each listed by name below the table.
- **Deciding factor.** What settled each tier. `policy`, `gates`, `size` and `label` are
  deterministic rules that force complex whatever the classifier says; when several hold, the
  first in that order is counted. `classifier` means no rule objected, so the classifier's
  confidence decided. `classifier_unavailable` means no rule objected and the classifier failed,
  so triage took the careful path. A false simple is always decided by the classifier, so this
  breakdown shows how much of your traffic actually depends on it.
- **Classifier unavailable.** Calls that failed after their retries. These pull requests are
  complex by default, which is safe but inflates the false-complex rate.
- **Estimated triage cost.** Answered classifier calls times `--cost-per-call`. Failed calls are
  assumed unbilled, and retries are not counted.

## How far to trust it

`sample.jsonl` holds 13 small public pull requests. It is a smoke test that shows the tool works
end to end, not evidence: with six simple labels, one mistake moves the false-simple rate by about
17 points, and zero mistakes says little.

A decision on auto-merge needs hundreds of labelled pull requests from your own repositories,
drawn the way your real traffic is, with your own `.github/tiered-review.yml` in place. Re-run it
whenever you change the threshold, the policy rules or the classifier model.

Back to the [README](../README.md).
