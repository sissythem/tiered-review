---
name: language-standards
description: Coding standards for Python, Go and TypeScript that the tiered-review standards reviewer applies to a pull request diff. Load only the file for each language the diff touches.
---

# Language standards

The standards reviewer uses this skill to judge code in a diff. Other reviewers may read it for context.

Apply only the files for the languages in the diff:

- [python.md](python.md) for `.py` and `.pyi` files
- [go.md](go.md) for `.go` files, `go.mod` and `testdata/`
- [typescript.md](typescript.md) for `.ts`, `.tsx`, `.mts` and `.cts` files

A language without a file here has no extra standards: judge it by the repository's own conventions alone.

## When the repository disagrees
The repository's own linters, formatter settings and contributor docs (for example `pyproject.toml`, `.golangci.yml`, `tsconfig.json`, `eslint.config.*`, `CLAUDE.md`, `CONTRIBUTING.md`) win over these files. Do not report code that follows the repository's config, even if it breaks a rule here.

Do not report what the repository's CI already enforces, such as formatting when a formatter runs on every pull request.
