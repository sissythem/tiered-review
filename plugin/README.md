# tiered-review plugin

The Claude Code plugin that reviews pull requests for tiered-review. It holds the review agents, one per dimension, and the skills they share:

- `review-rubric`: the severity scale, the evidence bar and one rubric per review dimension.
- `language-standards`: the coding standards each language is reviewed against.

The tiered-review service decides the tier and which dimensions run. This plugin only defines how each dimension is reviewed.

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

The review that tiered-review runs in CI loads this same plugin with `--plugin-dir`, so a local review and a CI review use the same agents and rubrics. The repository's own CI runs `claude plugin validate` on the marketplace and the plugin.
