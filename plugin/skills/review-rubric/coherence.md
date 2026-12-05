# Coherence

Does the change make the codebase more consistent or less?

On the simple tier, check only the first item: a second way of doing something.

## Flag a change that

- **Adds a second way** of doing something the codebase already does: another HTTP client, config loader, error type, logging style or test helper.
- **Leaves a migration unfinished**: it starts moving to a new pattern without finishing, or starts a new migration on top of one still in progress.
- **Relies on undocumented assumptions** about another module, such as call order, the shape of internal data or a side effect.
- **Patches around complexity** it could remove, for example a special case on top of a special case.
- **Could be done more cleanly** with what the repository already has.

## Method

- Search the repository for existing code that does the same job before reporting a second way.
- Name the existing pattern, with its file, that the change should use instead.

## Rules

- Consistency with the codebase beats a personal preference for another pattern.
- Agents often write a fresh helper rather than finding the existing one. Search before accepting new utilities.
