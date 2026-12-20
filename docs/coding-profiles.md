# Explicit Codex author profiles

Operators own `coding_profiles`, `default_coding_profile` and
`recovery_coding_profile` in private runtime configuration. The example defines
Sol (`gpt-6.1-sol`), Terra (`gpt-6.1-terra`) and Luna (`gpt-6-luna`) at medium
effort. These are static profiles. For planning and automatic selection, see the
[task routing guide](coding-routing.md#which-model-handles-my-task).
`model` is an exact OpenAI ID, `effort` is explicit, and `supported_efforts` is the
operator's verified model/worker compatibility list. Validate availability for
the configured account and installed worker image before enabling a profile;
syntax validation cannot establish provider access. Unknown/non-OpenAI IDs,
missing selections and efforts outside the declared supported combinations fail
before a worker dispatch. Luna does not accept ultra effort.

For an optional Astra author, configure a static profile with
`{"model":"gpt-6.3-astra","effort":"medium","supported_efforts":["medium"]}`.
Select it by name with triage and planning off. Active triage supplies its
own model pins. Verify the provider catalog inside each candidate image
before deployment. An unpinned legacy job follows the CLI default, which
can change with a harness update. Keep prior images available for rollback.

The existing evidence store records immutable job selections under
`coding_profile` and `recovery_profile`, without schema changes. Initial coding
and ordinary repairs reuse the default snapshot; both rebase conflict repairs
and rebased candidate repairs reuse the recovery snapshot. Transport retries and
restarts retain the snapshot even if runtime configuration changes. To change an
existing job's model deliberately, use a new job after operator inspection.

Configurations without `coding_profiles` retain legacy provider-default author
behavior, recorded with profile `legacy`. Before each default author invocation
the worker queries its authenticated Codex model catalog, pins the single default
model on `codex exec`, and records that pin in usage. The provider selects the
default effort. An unavailable or ambiguous catalog stops the invocation.
This compatibility path is not an explicit profile and cannot enable routing:
`coding_routing_enabled` with missing profiles fails. Historical usage rows remain
readable with no invented provenance. The planning route uses its own implementation pins in `coding_routing.profiles`. All profiles here are OpenAI; changing Sol to Terra or
Luna never supplies a different-family review. Existing independent QA, review,
GitHub checks and human approval remain required for the exact candidate.

Each invocation's usage JSON includes `author_provenance`: profile, requested
model, effort, resolved model, harness version and family. Its ledger phase is
`coding`, `repair`, `rebase_conflict_repair` or `rebased_candidate_repair`.
Failed/timeout runs retain provenance too. Resolved model remains null unless
Codex reports model metadata; the requested model is never used as a substitute.
The actual author container runs `codex --version` immediately before executing
Codex, using the same executable and environment. A failed version command stops
that container before author dispatch. Its output is read even on failure or
timeout, and stale output is removed before each invocation. If the container
cannot start or returns unrecognized version output, the measured version remains
null; a host CLI version is never substituted. Operators may set
`codex_harness_version` in private configuration to the version available in their approved worker image. Each invocation records
that declaration separately as `available_harness_version` (null when absent);
`harness_version` remains the actual probe result, even when it differs or is
unavailable. The declaration never substitutes for a successful probe.
Task status descriptions show persisted default and recovery profile selections,
including requested model and effort. Legacy selections show the latest evidenced
model for that phase when available. The usage ledger prefers a model reported
by the session, then the explicit model pin. A historical run without either
piece of evidence remains unknown.
Existing `usage --tasks` and `usage --daily` expose `author_runs`
with these settings and outcomes. Tokens and provider totals keep their existing
semantics. No credentials are included in these fields.

CLI verification used installed `codex-cli 0.179.0`: `codex exec --help` accepts
`--model` and `--config key=value`. Author commands pass `--model <exact-id>` and
`--config 'model_reasoning_effort="medium"'`, alongside existing isolation flags.
The reasoning setting is documented in the
[official OpenAI configuration reference](https://developers.openai.com/codex/config-reference).
Host CLI verification does not establish the version or account capabilities of
the separately installed worker image. Runtime version probing records that
image's version rather than assuming the host version.

## Coding skills and evidence

The coordinator supplies the [pstack TDD skill](https://github.com/backnotprop/pstack/tree/29cb34f1c58718080449719d3d2a120f5248b6aa/skills/tdd)
from its installed package. The runner mounts the bundled directory read-only at
`/etc/codex/skills/tdd` for the Codex author during coding and candidate repair.
The upstream license and explicit-invocation policy accompany the skill.
The implementation prompt tells the coder to read it for explicit TDD or
regression-test requests and for bugs with a cheap local reproduction. The coder
reports the observed results, including unavailable checks, in the existing JSON
report. Conflict-only workers stay scoped to their assigned paths.

For implementation tasks, authors consider which observable defect a changed
test would catch. Retry-sensitive changes call for replay and interrupted-write
checks. During a repair the coder traces the first wrong decision and tests
assumptions shared by unsuccessful attempts. For performance claims in implementation or benchmark deliveries, the author
compares equivalent completed work, counts errors and reports run-to-run variation.
The [source reviewer](qa-review-evidence.md) receives separate instructions.

## Sandbox smoke test

1. Use a disposable checkout and private state with the normal isolated worker
   image, egress and dedicated login. Keep publication and merge disabled.
2. For each configured profile, select it as default and recovery in private
   configuration. Confirm its model and effort against the installed worker's
   supported model settings; maintain `supported_efforts` from that verification.
3. Dispatch a trivial file edit with a manual test instruction. Inspect local
   author events, usage provenance and `usage --tasks`: requested model, effort,
   profile and worker version must match. A missing reported resolved model must
   remain null. A provider rejection must block the job, never fall back silently.
4. In that disposable environment, exercise an ordinary QA repair, a content
   rebase conflict and a rebased candidate QA repair. Verify phases and recovery
   profile choices, retaining original checkouts. Restart/retry with changed
   config and confirm the recorded choice is retained.
5. Set an invalid effort or missing default/recovery name on a fresh job and
   confirm an actionable validation failure before author dispatch. Read a legacy
   ledger and confirm unknown metadata stays unknown.

Local mocked regression tests do not supply independent acceptance. Before a PR
is ready, the operator must obtain exact-commit independent QA, different-model
review, passing required GitHub checks and human approval. Worker credentials and mounts remain scoped to the selected role.
