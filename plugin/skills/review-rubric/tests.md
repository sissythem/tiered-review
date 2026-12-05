# Tests

Would these tests catch the bugs this change could introduce?

## Check

- Tests are in proportion to the behaviour changed: one test per rule, not one per line.
- Each test asserts on an outcome the caller can observe.
- No two tests cover the same rule with the same kind of input.

## Findings

- **Cannot fail**: a test that passes whatever the code does, or that only asserts on a mock it set up itself.
- **Unguarded gate**: a check, guard or permission gate is added or changed, but no test fails when it is removed.
- **Missing rule**: a behaviour the diff adds with no test at all.
- **Duplicate**: a test that repeats another without covering anything new.

## Method

For each new or changed test, name a one-line bug in the code under test that it would not catch. If that bug is likely, report it as a gap.

## Rules

- Do not ask for tests of the language, the standard library or a framework's own behaviour.
- Do not ask for more tests to raise a coverage number.
- Agents often write tests that mirror the implementation. Check that the expected values come from the rule, not from running the code.
