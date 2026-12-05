# Architecture

Does the change fit the system it is part of?

Run this dimension on the complex tier only.

## Check

- **Fit**: how the change works with the system's other components and with the consumers of what it produces. Look for responsibilities moved to the wrong layer and for dependencies pointing the wrong way.
- **Placement**: whether the code belongs in this repository at all, or in a shared library, another service or configuration.
- **Public contracts**: CLI flags and output, schemas, file layouts, environment variables, events and APIs. A contract changed without its consumers changing, or without a migration path, is `blocking`.
- **Boundaries**: new coupling between modules that were independent, or a core module that now reaches for I/O.

## Method

- Find the consumers of every contract the diff touches: callers in this repository, documented users and anything that parses the output.
- Read the repository's documented architecture and check the change against it.

## Rules

- A finding names the component or consumer affected and what breaks for it.
- Do not redesign the system. Report where this change conflicts with the design that exists.
