# Simplifying Kodi delivery

Proposal against the current native and Kandev implementations.

## Make task state authoritative in one place

Native mode removes the Kandev HTTP dependency. It still stores a board card
with a workflow-step ID and a job with a separate state. Both capacity admission
and scheduled review read the card collection, find a card, check its column and
parse its description up to a status separator. A missing projection update can
therefore present as lost authorization. Capacity admission can repeat this scan
every 100 ms while waiting. See `capacity.admission`,
`Coordinator.scheduled_review` and `NativeBoard.tasks`.

First route operator edits, pause and cancellation through explicit job commands
with an expected revision. Keep unsubmitted drafts editable. Then derive the
column, progress and status text of accepted tasks from the job. Migrate by
comparing old and derived views before switching reads. Test that a stale view
cannot block valid work and that a real cancellation still prevents dispatch.
Keep the external adapter until supported installations have migrated.

## Make submission return a durable receipt

Today a busy delivery lock can reject a submission before registration.
The workspace path also orchestrates QA and review inside the submitting
process. Give CLI and automatic intake the same idempotent registration operation.
Return a job ID immediately. Let the existing coordinator resume the next
stage after disconnection. Preserve the separate serialized merge operation.
Test a disconnected client, duplicate submission and changed candidate.

## Recover the failed attempt at the point of failure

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
