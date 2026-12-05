---
name: review-rubric
description: Shared rules for reviewing a pull request by dimension, with the severity scale, the evidence bar and one rubric file per dimension. Use when reviewing a diff as one of the tiered-review dimension agents.
---

# Review rubric

A review is split into dimensions. Each dimension is run by a focused subagent that receives the diff and its own rubric file, and reports only findings within that dimension.

Only the intent dimension compares the diff with the pull request description. Every other dimension checks the code itself, not what the author claims it does.

## Dimensions

| Dimension | Rubric | Runs on |
| --- | --- | --- |
| Intent | [intent.md](intent.md) | both tiers |
| Correctness | [correctness.md](correctness.md) | both tiers |
| Tests | [tests.md](tests.md) | both tiers |
| Standards | [standards.md](standards.md) | both tiers |
| Design | [design.md](design.md) | both tiers |
| Retries | [retries.md](retries.md) | only when the diff touches background work, queues, schedulers or external writes |
| Architecture | [architecture.md](architecture.md) | complex tier only |
| Coherence | [coherence.md](coherence.md) | complex tier; a lighter check on the simple tier |

## Severity

- `blocking`: a bug, data loss, a security issue or a broken contract. It must be fixed before merge.
- `suggestion`: worth changing, but the pull request can merge without it.
- `nit`: optional polish. Use it sparingly.

## Evidence bar

Every finding:
- names the file and the lines;
- says what goes wrong and in which situation;
- has been verified by reading the code, including callers and history where they matter.

If you cannot show it from the code, do not report it. Do not speculate.

## Do not report

- Style that a formatter or linter already enforces.
- Praise or summaries of what is fine.
