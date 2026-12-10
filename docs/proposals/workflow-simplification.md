# Simplifying Kodi delivery

Design notes on the native board, external board compatibility and coordinator delivery.

## Make task state authoritative in one place

Native worker admission now uses the accepted job's state and scope. The
dashboard reads accepted scope from the ledger, and drafts remain editable.
Learning proposals retain their explicit readiness check. External board
installations still authorize stages against the external card. See
`board.permits_stage`, `capacity.admission` and `tests/test_capacity.py`.

For further simplification, audit the remaining card writes and operator edit
paths. Preserve cancellation, scope revision and learning approval semantics
when retiring redundant projections.

## Make submission return a durable receipt

Today a busy delivery lock can reject a submission before registration.
The workspace path also orchestrates QA and review inside the submitting
process. Give CLI and automatic intake the same idempotent registration operation.
Return a job ID immediately. Let the existing coordinator resume the next
stage after disconnection. Preserve the separate serialized merge operation.
Test a disconnected client, duplicate submission and changed candidate.

## Recover the failed attempt at the point of failure

A submission that loses admission now records its failed stage when ownership is
unchanged and no capacity claim remains. Generalize this recovery across stages.
Record candidate, stage, invocation, ownership and outcome together when a stage
ends. Expose one supported retry action with a cause and next step. Retry only
the failed stage when earlier evidence is valid for the same source and scope.
Retain ownership when remote execution is uncertain. Check deployment readiness
against reconciled execution state so an abandoned stage label alone cannot
indefinitely defer activation.

## Measure before adding more policy

Replay a short list of failures in disposable state: lost board update, busy
submission, provider rejection, worker exit and merge-base change. Measure time
to first actionable result, queue wait, repeated QA runs and manual interventions.
Compare median and p95 across equivalent candidates. Evaluate small changes
individually before expanding reviewer prompts, increasing effort or relaxing
acceptance requirements. Reuse the existing timing ledger and tests.
