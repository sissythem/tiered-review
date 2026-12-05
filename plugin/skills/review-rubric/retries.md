# Retries

Is the change safe when work runs more than once, stops halfway or runs late?

Run this dimension only when the diff touches background work, queues, schedulers or writes to external systems.

## Check

- **Runs twice**: a retried job, a redelivered message or a double click. Does it create duplicates, charge twice or send twice?
- **Dies between steps**: the process stops after the first write and before the second. Is the state left consistent, and does the next run recover?
- **Replays on old code**: a message or job queued before a deploy is processed by the new code, or the reverse. Do both versions understand the payload?
- **Idempotency**: writes use keys, upserts or checks so that repeating them is harmless.
- **What is retried**: only safe calls are retried, that is reads and idempotent writes, and only on transient errors. A retry on a validation error or a non-idempotent write is a finding.
- **Bounds**: retries have a limit and back off, and the final failure is reported.

## Rules

- A finding names the sequence of events, for example "the job is retried after the email is sent but before the row is marked".
- Agents often wrap whole functions in retries. Check what each retried call does.
