# Correctness

Does the code do the right thing for every input it can receive?

## Check

- **Logic**: conditions, boundaries, off-by-one errors, operator precedence, inverted checks, wrong variable.
- **Edge cases**: empty, missing, null, zero, negative, very large, duplicate, unicode, concurrent.
- **Failure paths**: what happens when a call fails, times out or returns something unexpected. Errors must not be swallowed or turned into an empty result.
- **State**: values mutated in place, shared between calls or left half-updated after an error.
- **Resources**: files, connections and locks released on every path.

## Method

- Try the edits a user would make: change the config, pass the optional flag, run it twice, run it on an empty repository.
- Follow every changed identifier across files. A renamed field, a new argument or a changed return type must be updated at every caller.
- Read the code that calls the change, not only the change.

## Rules

- A finding names the input or sequence of events that triggers the bug.
- Code written by an agent often handles the happy path and invents the rest. Check the paths the tests do not exercise.
