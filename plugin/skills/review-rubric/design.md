# Design

Is the code shaped so that it is easy to change, and no bigger than it needs to be?

## Check

- **SOLID, kept practical**: one reason to change per unit; depend on small interfaces rather than concrete details. Do not ask for abstractions with a single implementation and no test double.
- **Injected collaborators**: clocks, clients, file systems and subprocesses are passed in, not created deep inside the logic.
- **Small public surfaces**: expose only what callers use. Helpers stay private.
- **Size**: functions that do several things, or modules that mix layers, are findings.

## Over-engineering

Ask: is this over-engineered for what the repository is for?

- Every new option, mode, flag or variant needs a user today: a caller, a config entry or a test. One with no user is a finding.
- Generic frameworks, plugin systems or registries for a single case are findings.
- Layers that only forward calls are findings.

## Rules

- Name the simpler design, not only the problem.
- Agents often add configurability "for later". Treat unused flexibility as cost, not value.
