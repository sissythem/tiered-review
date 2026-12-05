# tiered-review plugin

The Claude Code plugin that reviews pull requests for [tiered-review](../README.md). It holds one review agent per dimension (intent, correctness, tests, standards, design, retries, architecture, coherence), a verifier that re-checks findings on the complex tier, and the skills they share:

- `review-rubric`: the severity scale, the evidence bar and one rubric per review dimension.
- `language-standards`: the coding standards each language is reviewed against.

The `/tiered-review:review-pr <base-sha> <head-sha> <simple|complex>` command runs the review: it picks the dimensions for the tier, runs their agents in parallel and prints the findings as one JSON object.

The tiered-review service decides the tier. This plugin decides, within that tier, which dimensions run and how each one is reviewed.

## Install locally

The repository is its own plugin marketplace. In Claude Code:

```text
/plugin marketplace add sissythem/tiered-review
/plugin install tiered-review@tiered-review
```

To try local changes without installing, start Claude Code with the plugin directory:

```sh
claude --plugin-dir ./plugin
```

## In CI

The review that tiered-review runs in CI loads this same plugin with `--plugin-dir`, so a local review and a CI review use the same agents and rubrics. There it runs headless with read-only tools and a minimal environment; see [security](../docs/security.md). The repository's own CI runs `claude plugin validate` on the marketplace and the plugin.
