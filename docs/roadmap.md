# Roadmap

Each step is one or a few small pull requests. Back to the [README](../README.md).

## Done

### Foundation
1. Repository bootstrap: tooling, CI and contributor docs (#1, #3)
2. Core vocabulary: models, errors, protocols, test fakes and builders (#2)
3. Path policy: risky paths that rule out the simple tier (#4)
4. Lockfile summaries, so routine dependency bumps don't read as risky (#5)
5. Gates and tier decision (#6)
6. Configuration: settings and the per-repository `.github/tiered-review.yml` (#11)

### Triage in shadow mode
7. GitHub reader (#10, #23)
8. Classifier state and the System One adapter (#9, #15, #16)
9. Triage service, CLI and logging (#21, #22, #25)
10. Walkthrough comment and state marker (#13)
11. Reusable workflow, used on this repository (#33)

### AI review in comment mode
12. Claude Code plugin scaffold and review rubric (#8)
13. Remaining review agents and language standards: Python, Go, TypeScript (#7)
14. Review orchestrator command and findings schema (#12)
15. Claude Code adapter with read-only tools and secret pre-scan (#14, #19, #24, #35)
16. Findings validation and inline review comments (#20, #28)

### Approvals and auto-merge
17. Outcome decision, check run, review and post services, `review` and `post` commands (#17, #18, #29, #32, #34)
18. Approval dismissal and auto-merge for the simple tier, pinned to the reviewed head (#30)
19. Prompt-injection scan and the security doc (#31)

### Incremental reviews and commands
20. Incremental reviews: a rebase with an unchanged diff carries the earlier outcome over, and new commits on a reviewed head are reviewed on their own (#26, #36, #38)
21. Comment commands: `@tiered-review review`, `full review`, `pause`, `resume` and `help` (#41, #42)
22. A versioned container image with the tool, Claude Code, gitleaks and the plugin, which the reusable workflow's jobs run in (#43, #44)

### Showcase
23. Benchmark: how often triage calls a complex pull request simple, and the cost of triage (#37)
24. Documentation pass

## Remaining

- A first live run: push the first tag so the image exists, then run in `shadow` mode against the real GitHub, OpenRouter and Anthropic APIs, then `comment` mode on this repository.
- A demo repository with example pull requests on both tiers.
- Making the repository public, then adding a release badge to the README and dropping the image's pull credentials from the docs.
