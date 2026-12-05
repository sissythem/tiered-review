# TypeScript standards

## Compiler and tooling
- `tsconfig.json` enables `strict` and `noUncheckedIndexedAccess`, so indexing an array or record yields `T | undefined`. A change that turns either off is a finding.
- Code passes typescript-eslint with the `strict-type-checked` config and is formatted by Prettier.
- An `eslint-disable` or `@ts-expect-error` names the rule and gives a reason. `@ts-ignore` is a finding.

## Types
- No `any`, explicit or implicit. Use a precise type, a generic or `unknown`.
- Data that enters from outside (HTTP bodies, `JSON.parse`, environment variables, files, messages) is typed `unknown` and validated with zod or a similar schema library before use.
- Do not use `as` to assert a type the compiler cannot check; narrow it instead. Non-null `!` assertions need a reason.
- Model states with discriminated unions on a `kind` or `type` field rather than several booleans or optional fields that only make sense together.
- Switches over a union end with an exhaustiveness check, such as assigning the value to `never`.
- Prefer `type` aliases and string literal unions to `enum`.
- Use `satisfies` to check a literal against a type without widening it.

## Data
- Mark data `readonly`: `readonly` properties, `ReadonlyArray<T>` or `readonly T[]`, and `as const` for literal tables.
- Return new objects rather than mutating arguments.

## Modules
- Use ES modules: `import` and `export`, with `"type": "module"` in `package.json`. No `require` or `module.exports` in new code.
- Libraries use named exports only. A default export makes renames silent and imports inconsistent.
- Use `import type` for type-only imports.

## Async and errors
- Every promise is awaited, returned or explicitly handled. A floating promise loses its errors and is a finding.
- Do not pass async functions where a callback's return value is ignored, such as `forEach` or event handlers, without handling the rejection.
- Throw `Error` subclasses, never strings or plain objects. Catch `unknown` and narrow before reading properties.
- Do not swallow errors in `catch` blocks that log and carry on.

## Structure
- Keep functions small and single-purpose, and modules focused.
- Isolate I/O behind small interfaces so the core logic stays pure and testable.

## Tests
- Use vitest. Organise tests by behaviour, with `describe` blocks named for what the code does.
- Use `it.each` for cases that differ only by data.
- Prefer small fakes passed in as dependencies over `vi.mock` of whole modules.
- Tests await everything they start, and use fake timers rather than real delays.
