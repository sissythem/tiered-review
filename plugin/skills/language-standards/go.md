# Go standards

Idiomatic Go as described in Effective Go and the Go Code Review Comments.

## Tooling
- Code is `gofmt`-formatted, with imports grouped by `goimports`.
- It passes `golangci-lint` with at least the default linters: errcheck, govet, ineffassign, staticcheck and unused. A `//nolint` names the linter and gives a reason.

## Layout
- Binaries live under `cmd/<name>/main.go`, kept thin: parse flags and config, wire dependencies, call into a package.
- Code that other modules must not import lives under `internal/`.
- Package names are short, lower case, single words, and say what the package provides. Avoid `util`, `common` and `helpers`.
- Exported identifiers have doc comments that start with the identifier's name.

## Errors
- Every returned error is checked. Assigning one to `_` needs a comment saying why it is safe.
- Add context when passing an error up: `fmt.Errorf("load config %q: %w", path, err)`. Use `%w`, not `%v`, so callers can inspect the cause.
- Inspect errors with `errors.Is` and `errors.As`, never by comparing strings or with `==` on a wrapped error.
- Error strings are lower case with no trailing punctuation.
- Handle an error once: either return it or log it, not both. `panic` is only for programmer errors, never for input or I/O.

## Context
- `ctx context.Context` is the first parameter of any function that does I/O, blocks or calls one that does.
- Never store a context in a struct field; pass it through each call.
- Do not pass `nil` for a context; use `context.TODO()` while wiring is incomplete.

## Interfaces and state
- Define small interfaces in the package that consumes them, with only the methods it calls. Return concrete types.
- No package-level mutable state: no global clients, caches or configuration set at runtime. Pass dependencies in.
- Prefer the zero value being useful over constructors that only set defaults.

## Concurrency
- Every goroutine has a clear owner, a way to stop (context cancellation or a closed channel) and someone waiting for it, for example via `errgroup` or `sync.WaitGroup`.
- A goroutine started without a way to stop it is a leak and a finding.
- The sender closes a channel, never the receiver. Guard shared state with a mutex or confine it to one goroutine.

## Resources
- Release resources with `defer` right after acquiring them: files, response bodies, locks, rows.
- Check the error from `Close` on anything written to, such as files and writers.

## Logging
- Use structured logging with `log/slog` and key-value attributes, not `fmt.Println` or `log.Printf`.
- Take the logger as a dependency rather than using the global default in library code.

## Tests
- Prefer table-driven tests with named cases and `t.Run`. Mark independent tests `t.Parallel()`.
- Keep fixtures and golden files under `testdata/`, with a flag such as `-update` to rewrite golden output.
- Test command-line tools end to end with `testscript` and txtar archives.
- Use hand-written fakes over generated mocks. Helpers call `t.Helper()`.
