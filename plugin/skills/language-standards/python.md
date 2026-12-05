# Python standards

## Types
- Every function signature is fully annotated, and the code passes pyright in strict mode. Flag new `Any`, untyped parameters and casts that paper over a real mismatch.
- Use built-in generics (`list[str]`, `dict[str, int]`) and `X | None`, not the `typing` aliases.
- A suppression names its rule, as in `# pyright: ignore[reportUnknownMemberType]`, and is a last resort. A bare `# type: ignore` is a finding.

## Data models
- Pydantic fields use `Annotated[T, Field(...)]` for constraints and descriptions.
- A default is written as `name: T = value`, never as `Field(default=...)`.
- Models that cross a boundary are frozen and reject unknown fields, unless they parse a third-party response that may grow.
- Read fields directly. `hasattr` and `getattr` on a model hide typos and defeat the type checker.

## Enums and branching
- Enumerations subclass `StrEnum`. `class X(str, Enum)` formats differently and is a finding.
- A branch over every member of an enum or union ends with `assert_never(value)`, so a new member fails type checking instead of falling through.
- Prefer guard clauses that return early to nested `if` blocks.
- A lookup table that should cover every key fails loudly on a missing one, not with `.get()` and a silent default.

## Errors
- Fail loudly. A `try`/`except` that logs and continues, returns `None` or an empty result, or catches `Exception` broadly hides bugs.
- Catch the narrowest exception that the code can actually handle, and re-raise with `raise NewError(...) from error` so the cause survives.
- No bare `except:` and no `except ...: pass`.

## Structure
- Imports go at the top of the module. A local import needs a stated reason, such as breaking a genuine cycle.
- No mutable default arguments. Use `None` and build the value inside, or a `default_factory` on a model.
- Functions stay under about 40 lines and modules under about 500. Past that, look for a responsibility to extract.
- No path hacks such as editing `sys.path`; run modules with `python -m`.

## Design
- Each external dependency (HTTP, subprocess, clock, filesystem) sits behind a small `Protocol` that the core depends on.
- The core is pure: it takes data and returns data, with no I/O and no imports from adapters.
- Adapters implement the protocols and translate library exceptions into the project's own domain errors at the boundary, so callers never catch `httpx` or similar types.
- Prefer plain functions and small classes to inheritance hierarchies.

## Tests
- Use in-memory fakes that implement the protocol rather than `unittest.mock` patches. Mocks that assert on calls tie tests to the implementation.
- Organise tests by behaviour, named for what the code does, not by method.
- Use table-driven `pytest.mark.parametrize` for cases that differ only by data.
- Test the project's behaviour, not that pydantic validates or that the standard library works.
- A test that cannot fail, or that asserts only that no exception was raised, is a finding.
