# Roadmap

Each step is one small pull request.

## Foundation
1. Repository bootstrap: tooling, CI and contributor docs
2. Core vocabulary: models, errors, protocols, test fakes and builders
3. Path policy: risky paths that rule out the simple tier
4. Lockfile summaries, so routine dependency bumps don't read as risky
5. Gates and tier decision
6. Configuration: settings and the per-repository `.github/tiered-review.yml`

## Triage in shadow mode (v0.1.0)
7. GitHub reader
8. Classifier state and the System One adapter
9. Triage service, CLI and logging
10. Walkthrough comment
11. Reusable workflow, used on this repository

## AI review in comment mode (v0.2.0)
12. Claude Code plugin scaffold with the first review agents
13. Remaining review agents and language standards (Python, Go, TypeScript)
14. Review orchestrator command and findings schema
15. Claude Code adapter with read-only tools and secret pre-scan
16. Inline review comments

## Approvals and auto-merge (v0.3.0)
17. Outcome decision and the `tiered-review/gate` check
18. Auto-merge for the simple tier
19. Prompt-injection defence
20. Incremental reviews (rebases with an unchanged diff are not re-reviewed)
21. Comment commands: `@tiered-review review`, `full review`, `pause`, `resume`

## Showcase
22. Demo repository with example pull requests
23. Benchmark: how often triage calls a complex pull request simple, and cost per tier
24. Documentation polish
