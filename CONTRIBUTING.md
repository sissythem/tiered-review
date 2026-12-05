# Contributing

Back to the [README](README.md). How the code is laid out is in [architecture](docs/architecture.md).

## Workflow

- Branch from `main`; `main` is protected.
- Keep pull requests small: one concern, ideally under 400 changed lines (lockfiles excluded), with its tests.
- Pull request titles follow [Conventional Commits](https://www.conventionalcommits.org) (`feat:`, `fix:`, `chore:`, `docs:`, `refactor:`, `test:`, `ci:`). Pull requests are squash-merged, so the title becomes the commit.
- The description says what the change adds, what it leaves out on purpose, and how to try it.

## Checks

CI runs these, and `uvx pre-commit install` runs them before each commit:

| Check | Command |
|---|---|
| Lint and format | `uv run ruff check`, `uv run ruff format --check` |
| Types (strict) | `uv run pyright` |
| Architecture | `uv run lint-imports` |
| Tests (90% branch coverage) | `uv run pytest --cov` |
| Config schema up to date (a test) | `uv run tiered-review schema > schema/tiered-review.schema.json` |
| Workflows | actionlint, zizmor |
| Secrets | gitleaks |

## Design rules

- `tiered_review.core` holds the domain models and decisions. It performs no I/O and imports no adapter; `lint-imports` enforces this.
- Each external dependency (GitHub, the classifier, the review agent) sits behind a small `Protocol` in the core. Adapters implement them and turn library errors into the project's own errors.
- Decisions are pure functions over frozen models. They are easy to test with tables of cases.
- Fail closed: when anything is missing, degraded or malformed, the pull request gets the more careful path, never an approval.
- Tests use in-memory fakes rather than mocks, and test behaviour rather than implementation.
