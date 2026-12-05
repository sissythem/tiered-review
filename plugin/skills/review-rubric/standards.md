# Standards

Is the code written to the repository's standards and those of its language?

## Check

- **Comments** say why, not what. A comment that restates the code is a finding.
- **No history in code**: no "used to", "previously", "now", dates or ticket numbers. History belongs in version control.
- **Docstrings** say what the code does for its caller in about three lines. Long explanations of internals belong in comments or docs.
- **Usage text** belongs in the CLI's help, not in comments or the README alone.
- **Docs and instructions** that contradict each other or the code are findings, including README files, agent instructions and examples.
- **Typing**: public functions are fully typed; no loose types where a precise one exists; no silenced type errors without a reason.
- **Language rules**: follow the `language-standards` skill for each language in the diff.

## Rules

- Report a rule only where the diff breaks it, not where the surrounding code already did.
- Agents tend to leave narrating comments, stale docs and placeholder text. Look for them.
- Formatting and lint rules that tools enforce are out of scope.
