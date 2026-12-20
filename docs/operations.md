# Operator guide

Keep the runtime config and credentials in a private directory outside Git. Use
`examples/config.json` and a fictional catalog from `examples/repositories.json`
as templates; populate your real values only in private storage. Directories
containing secrets should be owner-only, and credential files should be mode 0600.

## Install and configure

### Runtime continuous deployment

An operator can install a reviewed copy of `scripts/deploy_runtime.py` outside
the runtime checkout and customize the `deploy/kodi-update.service` example.
Enable `kodi-update.timer` to check main every two minutes. The updater uses the
host's existing GitHub read access; no inbound SSH endpoint or CI secret is needed.
Only the exact current main commit with a successful push QA run is activated.
Protected main and human merge approval remain the release authorization.

The updater holds Kodi's delivery lock, defers active or interrupted work, and
requires a clean runtime on main with the expected origin. It fetches and updates
only the runtime clone using a fast-forward, then restarts the coordinator.
A start failure restores the previous commit with `git reset --keep` and starts
it again. Check the updater journal and `git rev-parse HEAD` in the runtime to
verify activation. Systemd active status is a process check; functional health
still requires a disposable dashboard routing pilot after initial installation.
Keep the updater installation separate from canonical sources and worker mounts.

The coordinator requires Python 3.11+, Git, Docker, OpenSSH, OpenSSL and GitHub
CLI on the operator host. Build the sandboxed implementation/review image:

```sh
docker build -t omiro-worker:agy-1.3.3 -f deploy/Dockerfile.worker deploy
```

The checked-in QA image is a generic Python test environment. It intentionally
contains no application's dependency graph:

```sh
docker build -t omiro-qa:phase1 -f deploy/Dockerfile.qa deploy
```

Copy `scripts/qa_remote.py` to the independent QA host's private helper directory.
The existing transport uses `.local/lib/omiro-dev/qa_remote.py` and
`.local/state/omiro-qa/incoming/` on that host. Verify the SSH host key separately.
QA archives contain committed source only, have a size limit, and are extracted
into disposable workspaces. QA containers have no network, provider credentials,
host Docker socket, production mounts or hardware access.

Copy the service examples into the operator's user service directory and adjust
the checkout, config and helper paths for your installation. The default config
path is `~/.config/omiro-dev/config.json`; pass `--config` before the CLI command
when using another location. Do not commit the customized service definitions.

```sh
systemctl --user daemon-reload
systemctl --user enable --now kodi-egress.service kodi.service
```

Select `"board_backend": "native"` in private configuration. The native board
uses the configured repository catalog and SQLite ledger. To preview it before
connecting any services, run `python3 -m kodi.cli dashboard --demo`. For an
authenticated installation, follow [native dashboard activation](native-dashboard.md#activation).

## GitHub identity and protection

Use an owner GitHub CLI login for explicit repository administration. Register
a dedicated publisher App using the [example manifest](../examples/github-app-manifest.json).
Installations running the separate authenticated manifest setup helper can use
its `/setup/github` page. The organization and repository are operator environment inputs.
Install the App only on owner-authorized repositories. Its source permissions
are contents/issues/pull requests/statuses write and checks read; it has no
workflow editing, administration, deployment or protection-bypass permission.

Provider keys and installation metadata stay outside Git. The App owner must
accept any installation permission update. The operator-owned
`github/repositories.json` next to the App config scopes tokens without changing
installation grants. Public repository visibility is not needed to use Kodi.

Require human approval and exact-commit CI/acceptance on each target branch.
The operator-only source-pinning helper takes explicit repository/App inputs:

```sh
python3 scripts/protect_check_source.py --repository ExampleOrg/project \
  --app-id 12345 --check project-tests
```

This updates an already configured protection rule. The coordinator never grants
itself access or changes protections. Its read-only check inspection uses REST
check runs and statuses. Published CI repair additionally reads failed job logs with optional Actions read access. Include the build job name in the repository’s required checks to enable diagnostic repair for that job.

The publisher App authors PRs so a separate human can approve. If Telegram human
approval is explicitly enabled, the matching host owner GitHub login may submit
a commit-pinned review after an authenticated owner action. Neither identity is
passed to model workers. See [Telegram control](telegram-control.md).

## Canonical repositories and QA profiles

Use separate canonical clones, never running production directories. Keep them
on `main`, clean and fast-forwardable, with a single matching origin. Kodi fetches
upstream main before implementation and before publication. It never force-resets
or deletes operator work. Dirty checkouts, divergence and unexpected branch/head
changes require inspection.

The generic suites are `system` (this project's unittest suite), `repository`
(the selected repository's `.kodi/qa.py`) and `astro` (a locked offline build).
Additional suites belong in an owner-only JSON file on the QA host:
`~/.config/omiro-dev/qa-profiles.json`.

```json
{
  "application": {
    "image": "my-application-qa:reviewed",
    "command": "python -m pytest tests -q -p no:cacheprovider"
  }
}
```

This file is private operator configuration, not issue input. It can also
override a built-in suite's command/image. Keep application dependency manifests,
custom images and hardware/deployment instructions with the application or in
private operations storage. Rebuild and validate the image after dependency
changes; QA jobs do not install packages or gain internet access.

QA profiles also accept bounded integer budgets: `memory_mb` (256–8192,
default 2048), `cpus` (1–8, default 1), `pids_limit` (32–1024, default 128),
`tmp_mb` (16–2048, default 256), `timeout_seconds` (1–600, default 600), and
`scratch_mb` (1–16384, default 1024). Archive and expanded source bounds remain
1–512 MiB in bytes, default 50 MiB. Scratch is a minimum free-space
check, not a quota on workspace writes; expansion plus scratch must fit before
extraction, and scratch must still fit before checks. No host cleanup is performed.

Declare required image executables in `tools` and preinstalled offline files or
directories in `dependency_paths` (absolute paths under `/opt/` or `/usr/`).
Optional `checks` add commands after the profile command. Lists are limited to
64 nonempty entries; unknown options and invalid types/bounds fail validation.
A built-in suite always runs its original acceptance command first, even when
an operator supplies another command. A failing check stops subsequent checks.
The helper preflights Docker, free space, the locally available image and declared
tools/dependencies before expensive checks. Astro additionally compares its lock
and verifies cached modules. Both preflight and checks run with no network,
no image pulling, read-only image filesystems and the same resource restrictions.
Required packages must already be in the image; dependency declarations do not
install anything or guarantee that an undeclared dependency exists.

Each result records the exact SHA, selected suite, private profile snapshot and
ordered checks, including preflight failures. Keep full results in private QA
evidence; public review summaries continue to filter operator metadata.

Manual verification (disposable QA environment only):

1. Configure a private repository suite with `cpus: 2`, `memory_mb: 4096`,
   `tools: ["python"]` and a known preinstalled `/opt/` dependency path. Run the
   helper through the existing QA transport for a committed candidate. Confirm
   passing evidence contains its exact SHA, profile and ordered checks.
2. Add an extra failing check and a later marker check. Confirm failure and that
   the later marker is absent. For `system`, override the command with a harmless
   echo and confirm the unittest acceptance command still executes first.
3. Set `cpus` to 9 or a boolean. Confirm validation refuses the profile.
4. Declare a nonexistent executable. Confirm `preflight_failed` with missing
   tooling and no acceptance-check output.
5. Declare a nonexistent `/opt/` dependency, then select a nonexistent local
   image. Confirm clear offline-dependency/image failures without image pulls.
   For Astro, use a changed lock and confirm preflight fails before building.
6. In a mocked disk-usage regression or disposable constrained filesystem, make
   free bytes smaller than expansion plus scratch. Confirm scratch failure occurs
   before extraction/checks; do not fill or clean a shared host to test this.

The optional Astro image uses `deploy/Dockerfile.qa-astro` plus the selected
site's package manifests in a private build context. Runtime QA compares the
exact lock and copies preinstalled dependencies into a disposable workspace.
A new lock requires an operator rebuild. Hardware tests require a separately
authorized bench; syntax checks are not proof of physical device behavior.

## Repository onboarding and tickets

Use an explicit operator catalog and reviewers:

```sh
python3 scripts/onboard_repositories.py --config /private/path/config.json \
  --catalog examples/repositories.json --reviewer owner-login
```

The helper validates existing App access, creates canonical clones, records
required checks/reviewers, and generates read-only dashboard mounts. It cannot
grant installation access. New repositories stay disabled until their reviewed
QA entry point is merged. Explicitly enable them after validating the full path.
Automatic merging remains separately controlled and defaults off for new repos.

Select the repository on the native dashboard before moving its draft to
Ready. The native board builds repository selections from the operator catalog.
Missing, unknown or ambiguous selections are blocked. Integrations can still use
an explicit `Repo: <catalog-key>` description line, which takes precedence over
the dashboard selection. Only configured, enabled repositories can dispatch. Requirements should
include observable acceptance criteria and manual reproduction instructions.

External assistants may create native drafts and request dispatch through this approved
queue. They receive no Docker, publisher, notification or production authority.
Do not import their private memory or operational transcripts into worker prompts.

## Workers and independent review

Codex uses a dedicated operator-approved login under the configured state dir.
Gemini review uses a separate Antigravity login, explicit model pin and the
sandbox image's verified CLI release. Model availability is provider-controlled;
verify it in the dedicated reviewer environment before changing the pin. Failed
launches, ERROR terminal results and denied actions never count as reviews,
even when an approving partial response is present. Reviewers inspect source and
operator build evidence rather than installing dependencies or release artifacts.

See the [model routing guide](coding-routing.md#which-model-handles-my-task) for
Astra or local planning, Antigravity authoring, Codex review and the isolated
Qwen worker socket. Superprivate jobs require a second local model family for
review. The following HTTP settings apply to the separate text-only review path.

An optional local reviewer can be configured using `qwen_url`, `qwen_model` and
`qwen_env`, with a model-scoped key. Use HTTPS, or HTTP only inside an encrypted
private network. Do not disable certificate verification. No paid fallback is
automatically configured. Usage records report measured time and provider counts;
unknown token counts stay unknown rather than becoming invented prices.

## Review context budget

`review_context_max_chars` bounds the assembled review prompt in characters. It
defaults to 200000 and accepts integers from 1 through 1000000; booleans and
non-integer values are rejected before invoking a reviewer. Operators may set
250000 after checking the configured reviewer's actual token context capacity
and reserving space for its response. Character counts are not token counts.

This setting applies to the complete candidate diff, requirements, author report
and changed-file context before primary review or fallback. The independent
100000-character diff limit remains unchanged. Nothing is truncated to fit; an
over-budget error reports the actual and configured sizes. The Antigravity worker
policy is included in this budget. Repository context, harness instructions and
response tokens also need capacity in the selected provider. Increasing this budget does not grant acceptance or
resume blocked jobs. Test with a disposable prompt above the default but below
250000: the default must reject it, the override must retain it in full, and an
override below its size must reject it before either reviewer is invoked.

## Reviewer quota fallback

When Antigravity explicitly reports exhausted credits or subscription quota, the
coordinator automatically tries the operator-configured Qwen reviewer once for
that candidate. This requires all of `qwen_url`, `qwen_model` and `qwen_env` to
already be configured. No endpoint, credentials or paid provider is added
implicitly. Set `reviewer_fallback` to `null` to disable fallback; the default is
`"qwen"`. The primary reviewer remains the first choice on subsequent reviews.

Fallback uses the same complete diff and candidate SHA, validates the structured
verdict, records the actual provider/model and usage, and retains primary worker
logs. Authentication failures, ordinary rate limits, invalid reviews, denied
actions and rejected verdicts do not trigger fallback. Failed fallback blocks the
job normally. Codex cannot review its own model family. Already blocked jobs
still require inspected recovery; this change does not requeue them.

Manual verification: in a disposable coordinator environment with configured
Qwen, simulate an Antigravity quota error, then confirm one Qwen review and
commit-bound evidence naming Qwen. Repeat with fallback disabled, authentication
failure and a negative verdict; confirm no fallback acceptance. Verify independent
QA, CI and human approval are still required before merging.

## Observe, recover and approve

```sh
python3 -m kodi.cli --config /private/path/config.json list
python3 -m kodi.cli --config /private/path/config.json usage --summary
python3 -m kodi.cli --config /private/path/config.json usage --daily
python3 -m kodi.cli --config /private/path/config.json usage --tasks
journalctl --user -u kodi.service -u kodi-egress.service --since today
```

Private state includes job evidence, model output and recovery checkouts. Keep
it out of the dashboard, public source, PR attachments and model-worker mounts
for other tasks. OS-released locks serialize coordinator Git/merge operations.
Interrupted execution is blocked for inspection; uncertain publication is not
blindly repeated. Preserve artifacts and inspect branch identity before recovery.

Positively identified transport failures receive two bounded retries with
persisted budgets and backoff. Authentication, permission, billing and unknown
failures require inspection. Authenticated model streams permit five minutes of
idle reasoning, while overall worker runtime/resource limits remain in force.

Fresh rebase conflicts are handled in isolated copies with bounded author repair.
Sensitive paths, symlinks, binary conflicts, out-of-scope edits and unresolved
markers stop automation. Original and failed checkouts remain available. Rebased
QA/review regressions have a separate bounded repair budget without resetting
original coding attempts. Each new candidate reruns full offline QA and
complete-branch different-model review before a leased PR update.

Before human-review handoff, Kodi checks the recorded head, remote branch, clean
checkout and current main ancestry. Each delivery rechecks exact-commit acceptance,
required CI and configured-human approval. Durable request identities include the
job, PR, head, base and requirements; observed approval followed by revocation
starts a fresh request identity. Existing same-SHA approvals and pending GitHub
requests are respected. GitHub retries reconcile pending requests first. Owner
notifications reserve their identity before sending: an uncertain send is retained
for inspection rather than repeated after restart. Candidate changes retain the
previous head/base and a code-delta summary without transferring acceptance.

Manual verification in disposable state: finish QA, review and CI in different
orders and confirm no approval request until all pass. Repeat ticks and reopen
the same Store database; confirm one request for the stable identity. Observe
exact-SHA approval, revoke it, then confirm one renewed request. Advance main
or change the remote head and confirm the handoff reports a validation blocker.
After a replacement candidate passes fresh gates, inspect the old/new commit and
base summary. Simulate a lost owner-notification receipt; confirm restart retains
the uncertain-delivery warning and does not resend. These local checks do not
replace independent exact-commit QA, different-model review, CI or human approval.

Operator-enabled auto-merge rechecks human approval, branch identity, the verified
head, current main and required checks. A changed base requires fresh validation
and usually new human approval. Native protected merge requests are commit-pinned
and serialized. Models never approve, merge, change policy or deploy. Merged and
closed PRs receive durable terminal board/notification delivery.

## Public-source releases

Keep private operations outside this tree. [The release guide](public-release.md)
explains the automated privacy check, optional private denylist, clean export and
why historical commits/PR discussions must remain private unless separately
reviewed. Publication is an explicit owner action, not a setup-script side effect.


## Usage reporting semantics

Daily reports group usage by its ledger timestamp converted to UTC. A run crossing
midnight is attributed to its completion date; the ledger cannot reconstruct
per-token timestamps. Task reports include the dashboard task ID, repository,
state and PR URL, including tasks with no recorded usage. Existing ledger and
evidence records are available immediately without a migration.

Provider totals include all recorded worker runs, including failures and recovery.
Missing or invalid input/output counts make that provider total unknown; zero
remains zero. A review iteration is a persisted, validated review verdict,
including rejected verdicts and revalidation of the same commit. Transport
retries and failed launches are worker runs, not completed review iterations.
QA runs count persisted QA evidence; coding attempts use the coordinator's
persisted attempt counter. These counts are operational activity, not acceptance.

`python3 -m kodi.cli usage --summary` groups measured usage by provider.
Use `usage --daily` for UTC totals and `usage --tasks` for per-task runs,
attempts, QA and review iterations. The native dashboard's Stats view reads
local ledger data. See [Codex model accounting](coding-profiles.md) for the
difference between a requested pin and a model reported by the session.

For installations using external accounting, `sync-usage --status` inspects
delivery counts and `sync-usage --limit 100` runs a bounded backfill and retry.
The optional `deploy/kodi-usage.service` and timer deliver frozen events outside
task execution. Back up the outbox with the ledger and preserve its instance
identity. Inspect quarantined records before retrying an uncertain delivery.

Manual verification: run both reports against a disposable state database with
two UTC dates, a task with usage and a task without usage. Confirm task IDs match
the board, unknown tokens remain unknown, and rejected and approved review
verdicts each count once. Refresh a task description and compare its provider
and iteration totals with the task report.

## Large repository QA exports

The default sender and independent receiver still cap source archives at 50 MiB
and reject links. A trusted operator may select a larger bounded export for a
repository that requires it: set `qa_archive_max_bytes` in coordinator config and
`archive_max_bytes` plus `expanded_max_bytes` in the selected private QA profile.
Each bound must be a positive integer no greater than 512 MiB. The receiver's
profile is authoritative; request payloads cannot increase it.

`materialize_internal_links: true` in that private profile permits aliases to
committed in-tree files/directories. The extractor validates the full archive
before writing source, then copies target bytes as regular files/directories.
It never creates symlinks or hardlinks. Absolute/escaping targets, dangling or
cyclic links, file/directory collisions, special files, duplicate paths, and
expanded byte/entry budget overruns fail closed. The export is a materialized
source view: tests requiring symlink identity need a separately reviewed QA path.
No archive exclusions or guessed replacement contents are applied.

A private profile may also set `memory_mb` to an integer from 256 through 8192
for memory-intensive compilers; the default remains 2048 MiB and swap is capped
to the same value. Network isolation, CPU, PID, mount and runtime limits do not
change.

Both sender and independent helper changes require reviewed installation before
use. Configure a dedicated suite rather than overriding other repositories'
profiles. The network, credentials, mounts, runtime budget, and approval gates
remain the same. First verify a disposable archive with a file alias and a
folder alias, and confirm traversal/dangling/cycle fixtures fail before any
source file is written.

## Asset review preparation

Review material is read as bytes from the merge base and exact candidate Git
objects. UTF-8 source patches and candidate context remain complete within the
existing 100,000-character diff and 200,000-character context limits. Binary and
non-UTF-8 changes list both versions' paths, blob IDs, modes, byte sizes and SHA-256
identities. A tool-enabled reviewer must inspect those objects with read-only
Git/file tools and image tools when supported, and return blocking findings when
inspection is unsupported. The text-only Qwen endpoint cannot review assets or
receive asset-review quota fallback; configure a tool-enabled reviewer instead.

After preparation failure, retain the original blocked job, checkout and evidence.
Inspect its recorded candidate SHA and clean checkout before retrying review of
that same job; do not delete/reclone it, requeue coding, or manufacture acceptance.
A review retry alone does not change blocked state or authorize publication.
Existing independent QA evidence remains commit-bound; changed commits need fresh
QA and different-model review. Required GitHub checks and human approval remain
mandatory.

Manual verification: in a disposable repository change a raw non-UTF-8 asset
without NUL bytes alongside a source file. Confirm review includes the complete
source patch and both asset identities, then inspect both asset versions using
the listed blob IDs. Try an unsupported format and verify a blocking finding;
try a text-only reviewer and verify an actionable preparation error with no new
review evidence. Retry the original candidate with a supported reviewer and
confirm original QA evidence and checkout remain intact.

For acceptance of the coordinator change itself, record the candidate commit and
confirm independent offline QA, a different-model review of the entire candidate,
all required GitHub checks, and human approval at that commit. Local regression
tests (including simulated worker verdicts) verify gate enforcement; they do not
provide those independent acceptance records. A files-only repair must leave
acceptance pending until the authorized operator completes these steps. Preserve
the blocked job and its evidence throughout that handoff.

## Worker filesystem handoff smoke test

Each invocation mounts a fresh `<role>-worker-*` directory at `/output`.
Host logs and validated result copies are stored separately under
`<role>-evidence/attempt-*`, which is never mounted into workers. The attempt's
`worker-output.txt` identifies the retained untrusted directory. Recovery retry
archives continue to copy the host output tree; the original worker directories
remain alongside it for inspection. Legacy `<role>-output` directories are
never reused as trusted evidence. Treat their contents as untrusted, including
when inspecting or copying them manually. Results must be ordinary files opened
relative to a pinned directory descriptor with no-follow and nonblocking flags,
and are limited to 1 MiB. Invalid results cannot produce a successful invocation.

Disposable container smoke test (requires an already available worker image):
create a temporary checkout and job directory, with a sentinel containing
`untouched` outside the checkout and worker output. Use a disposable test harness
in place of the provider command which creates `/output/events.jsonl` and
`/output/stderr.log` symlinks to that sentinel's absolute host path and writes a
normal JSON `/output/result.json`. Invoke `run_worker` with the existing
`docker_args` restrictions, temporary state/auth/proxy directories and no real
credentials. Confirm the sentinel is unchanged, the result succeeds and host
logs appear only in `<role>-evidence/attempt-*`. Repeat for author and review
(the review checkout must remain read-only). Replace `result.json` with a
symlink, FIFO, directory, missing file, malformed JSON and a file over 1 MiB;
each invocation must fail promptly without acceptance evidence, retaining host
logs and usage. Retry after a valid attempt with no result and confirm that the
earlier result is never reused. Remove only the disposable fixture afterward.
Never use real configuration, login or credential files as test targets.

The local simulated regressions are in `tests/test_worker_handoff.py`. They do
not replace exact-commit independent QA, different-model review, required GitHub
checks or human approval for this patch.
## Waiting for review

An unavailable GitHub review lookup on an idle PR leaves the ticket in human
review for another poll. Missing reviewer configuration, confirmed head drift
and uncertain merge operations still block. A previous handoff record is
historical evidence only. An owner recovery from a coordinator failure can
restore human review only after revalidating the same candidate, base,
requirements and passing checks with an open PR still awaiting approval.
See [Slack recovery](slack.md) for the user commands.

## Incomplete implementations

Board implementation jobs using Codex [resume their own coding thread](agent-continuity.md).
An older ticket stalled before session pinning can enter its first thread
through the existing inspection and resume commands. This requires a previous
recovery, a completed Codex attempt followed by a rejected incomplete report,
an unchanged tracked checkout matching both the recovery and stalled checkpoint,
and remaining budget. An older author could report an incomplete implementation
with the learning-only `no_change` fields. That rejection skipped checkpoint
creation. In that case, adoption requires a matching continuation checkpoint
from the immediately preceding attempt, after the last recovery. The report
must contain the standard fields plus only those two learning fields and
claim no acceptance. This exception never grants automatic retries, successful
delivery or new permissions. The preview flags this transition with `adopt`. It can
only run once. The native Slack owner can request the same transition in scope.
Do not delete a session directory to retry a job.

Kodi continues incomplete implementation work in the same checkout. Each turn
consumes a normal attempt. The first incomplete report without an explicit
blocker can trigger a correction. Further turns require a new observed Git
state within the configured attempt limit. Repeated edits, returning to an
empty checkout or exhausting the budget stop the loop. The digest covers
tracked diffs, Git status and the contents and modes of new regular files.
An edit does not prove correctness.

### One-time recovery after budget exhaustion

An operator can grant one to five additional attempts to an idle native
ticket after a completed coding turn exhausts its budget.
Require a rejected incomplete implementation, retained tracked edits, matching
checkpoint, no explicit blocker and no commit or PR. The recorded author provider must match.
Codex uses the active Sol profile with planning disabled. Set it to medium
effort for Sol medium recovery. Gemini uses the configured Antigravity
[highest tier](coding-routing.md#which-model-writes-the-most-complex-changes).
Planned and local tickets are ineligible. Inspect the actual diff and new files.
Older checkpoints tracked only the names of new files. The inspection digest
binds their current contents and modes as well as the grant and selected profile.

```sh
python3 -m kodi.cli job-control inspect-incomplete "$job" --extra-turns 5
python3 -m kodi.cli job-control resume-incomplete "$job" --extra-turns 5 \
  --digest "$digest" --owner-reference "$reference"
```

Use the digest from the inspection and a non-secret operator reference.
Only the host CLI can grant these turns. Codex resumes its pinned thread. Gemini keeps the checkout.
An unchanged partial turn stops recovery. QA, review, publication and approval
requirements remain in force. The global budget stays unchanged.

### Other incomplete reports

A bare `delivery_status=blocked` can describe partial work. Kodi requires
behavioral evidence, only standard implementation fields, and a changed,
nonempty checkout during that turn before continuing. A structured blocker,
question or permission request stops this path. A claim in free text cannot
authorize additional capabilities. The next attempt receives bounded
evidence as untrusted context and runs under the same permission policy.

For a ticket blocked before these checkpoints existed, the existing inspection
and resume commands can admit tracked edits after clean recovery once.
A later bare partial report after a tracked recovery also permits one inspected
resume if the tracked patch changed and no engineering checkpoint exists. Both paths
require a completed attempt, a subsequent rejection, an unchanged index,
branch, requirements and base, and a fresh matching checkout digest. A business question still uses
clarification. No repair grants publication or merge authority.

Operators can set a repository's optional `worker_image` and
`worker_guidance` to select an author image and describe its build commands.
Derive it from the trusted worker image. Pin it locally, preload verified SDKs
and offline dependencies, and use per-invocation scratch space under
`/output`. Avoid shared writable caches or storing builds in the login home.
Only the coding dispatch changes. Review, independent QA, network restrictions,
resource limits and the read-only container root remain unchanged.

For a previously blocked native ticket, inspect the tracked edits, fix the
underlying cause, then run `job-control inspect-incomplete JOB`. Verify the
base, requirements and patch digest before running
`job-control resume-incomplete JOB --digest DIGEST --owner-reference REFERENCE`.
A first attempt explicitly reported as unimplemented can also be recovered
from a clean checkout. Untracked, ignored or modified files prevent this
clean restart. All existing attempt and approval gates still apply.
If that clean restart also returns without edits, inspect the technical
constraint and the original requirements. A preview marked `guided` allows
one host retry with a new `--diagnosis`. This requires a completed worker,
a later rejected implementation report, the same unchanged clean checkout
and remaining attempts. An explicit blocker field, permission request or
pending question prevents this path. Neither a Slack command nor a repeated
diagnosis can start this retry. The operator must verify that the new
information actually addresses the constraint. Kodi only compares normalized
text for repetition. The diagnosis never expands the approved scope.

The host argument `--diagnosis` passes up to 1200 characters of
non-secret, independently verified findings to the next coding attempt.
Recovery requires an idle unpublished job, its original task branch,
an incomplete implementation report or confirmed author timeout, remaining
attempts and the unchanged Blocked task. It queues the same ticket. The worker rechecks the patch and Ready
task before continuing. Untracked files, changed identity, an uncertain merge,
or another failed recovery require separate inspection. Never reset a budget
or treat a Slack message as approval.

A coding worker reaching its deadline can receive one longer attempt per job
after successful container removal and verification of tracked edits. The
next attempt gets twice the coding time, capped at 1800 seconds. Each attempt
counts against the original budget. A failed cleanup leaves worker ownership
uncertain and requires inspection. Never reconcile on elapsed time alone.
Review, QA and delivery deadlines remain unchanged. See [Slack](slack.md)
for previously blocked author timeouts.

## Scoped retained-candidate recovery

The host CLI supports `recover preview JOB --stage qa|review`, followed by
`recover authorize JOB --stage STAGE --digest DIGEST --owner-reference REFERENCE`
and `recover apply JOB --stage STAGE --digest DIGEST`. The reference records a
separate, scoped owner instruction; issue text and historical approvals are not
authorization. Preview opens existing state read-only and performs only read-only
Git and GitHub remote inspection; it does not call the board adapter. Board-originated
plans report pending authoritative task inspection and are not marked resumable
until authorization and apply independently check the live task state and
requirements. Its digest binds the candidate, requirements, dispatch,
evidence, identity, base and consumed budgets. Missing legacy dispatch provenance
requires operator inspection. Coding, publication and merge recovery remain
inspection-only. Apply never publishes, recreates PRs, or schedules coding.

Preview includes the current stored requirements in its JSON inventory so the
operator can inspect stale-requirements blockers. Treat this output as private
operational data; raw dispatch records and worker artifacts remain omitted.

Apply holds the existing delivery lock and records its claim before invocation.
An interrupted claim is never replayed automatically: inspect preserved artifacts
before issuing another scoped authorization. A completed retry is idempotent.
QA recovery can leave review blocked for a separate preview and authorization.
Same-commit review recovery retains QA and the existing PR. Local/mocked tests
are regression evidence; independent acceptance, CI and human approval remain
separate requirements.

`recover track JOB` refreshes status, blockers, commit, PR and usage on the
original board task for board-originated jobs. Missing tasks or changed
authoritative requirements require inspection before refreshing. For internal
jobs it associates a deduplicated tracking task in Backlog, then uses
the same status reporting. This is tracking only: it does not authorize execution or
move a task to Ready. An operator must inspect legacy provenance and deferred
work separately. Board recovery requires the authoritative task to be Blocked
with unchanged requirements. Paused, cancelled, Backlog and deferred work cannot
be recovered by time, restart or available capacity.

Manual verification in disposable fictional state: retain a clean review-failed
candidate with passed exact-SHA QA and an existing PR. Preview twice and compare
state and checkout bytes; authorize its digest and apply twice, confirming one
review invocation, unchanged QA/PR and attempts. Repeat with a dirty checkout,
changed requirements/base, unknown remote head and exhausted budget; each must
block before invoking a worker. Hold delivery.lock during apply and interrupt a
claimed retry; verify concurrent apply and restart cannot replay it. Confirm a
deferred job numbered 48 and its artifacts remain unchanged.
After changing the stored requirements, confirm preview displays the revised text,
reports stale requirements, and rejects authorization using the previous digest.

Manual tracking verification: in disposable fictional state, run `recover track
JOB` twice for a board-originated blocked job and an internal job. Confirm both
task descriptions show the retained status and actionable error, commit and PR;
the original task is reused, internal tracking creates only one task, and neither
workflow position nor recovery authorization changes. Change the original task's
requirements or remove it and confirm tracking refuses to overwrite or replace it.
## Provider-aware review assembly

The implemented provider-aware builders are opt-in via the boolean
`provider_aware_review_context` setting (default `false`). Defaults preserve the
existing changed-file context and Qwen fallback admission. Enable this mode only
after an offline size/capability preflight for every intended provider: the full
Qwen repository material can exceed the budget even for a small patch. Code and
regressions do not require a live provider experiment or configuration rollout.
The following mode descriptions apply when the setting is `true`.

Antigravity receives the complete cumulative patch, requirements and author
report, plus read-only access to the clean exact candidate checkout. Full changed
files are no longer duplicated in that prompt. It must inspect surrounding code,
callers and dependencies through tools. Checkout drift blocks preparation.
Gemini retains the existing changed-file context behavior.

Qwen independently assembles all committed candidate text files, including
unchanged callers and dependencies, for both direct review and quota fallback.
It fails closed for non-text dependencies, symbolic links, non-blob entries,
secret-shaped paths or material above the budget; it never samples files. Changed assets retain the
tool-enabled reviewer requirement. A compact primary fitting the budget does not
guarantee its text-only fallback will fit. Existing independent QA, different-model
review, CI and human approval gates remain required.

Each actual provider invocation records a commit-bound `review_context` evidence
entry with the assembled prompt's character and UTF-8 byte sizes. These measure
coordinator material including worker policy, before harness additions, not token
savings.
Provider-reported usage remains attributed separately to each provider, including
failed primary attempts; tool-read volume is not inferred from prompt length.

Manual verification: run `python3 scripts/review_context_pilot.py` for a disposable
Git fixture with two repairs and an unchanged caller. Its reproducible material
sizes are 42234 characters before, 207 compact and 42276 for Qwen. Tokens and
credits remain unmeasured. Run the multi-commit regression with
`python3 -m unittest discover -s tests -p test_review_assets.py -v`; inspect its
primary and fallback assertions, upstream exclusion, budget failure and dirty
checkout rejection. Mocked verdicts provide regression evidence only. No live
provider experiment or service operation is needed for this pilot.
## Readiness dependencies

Repository catalog entries may declare `onboarding_dependencies` as a list of
stable prerequisite IDs and `readiness` as a list of records. Each record has
`id`, `repo` (the catalog key), and a nonempty `checks` list. Each check requires
`id`, `state`, `actor`, `reason`, `action`, and an evidence reference. Only
`state: resolved` with evidence satisfies a check. Feature descriptions may add
`Dependency: <id>` lines; these supplement repository prerequisites. Keep this
operator catalog and its evidence outside Git. Preparation never changes
`enabled`, permissions, task priority or approval requirements.

Dependency-blocked Ready tasks retain their priority and original identity; sync
reports the prerequisite reason and reevaluates them on subsequent runs. It does
not move Backlog tasks to Ready. Queued jobs are checked again before claiming,
so disabling a repository or reopening a prerequisite prevents dispatch without
resetting candidate, PR, retries or evidence. CLI `list` and board progress show
separate dependency and acceptance blockers. Missing or duplicate linked records
fail closed.

Use `link-failure JOB --identity STABLE_ID --evidence-file PRIVATE_JSON` on the
trusted coordinator host to record already confirmed unrelated upstream work.
The JSON requires `task` (the separate work identity), `check`, exact 40-character
`baseline_sha` and `candidate_sha`, comparable reproduction `conditions`, sanitized
`evidence` references, an unrelatedness `reason`, responsible `actor`, and
`confirmed_unrelated: true`. Repeated records update the same identity and retain
reciprocal feature job links; changing evidence never creates replacement work.
This command neither creates external tickets nor authorizes workers to do so.
Unconfirmed failures remain normal QA/review blockers. Separate tracking does
not remove the acceptance impact: linked failures block the acceptance gate even
if the upstream task is marked resolved or a waiver flag is supplied. There is
no owner waiver implementation in this coordinator, so this change introduces
none. QA and review are also bound to the feature requirements digest; changed
requirements require fresh evidence while earlier evidence remains stored.

Manual verification in disposable state: configure an enabled fictional catalog
entry with a blocked prerequisite, place a linked feature in Ready, and sync.
Confirm no issue or worker starts and inspect the actor and next action. Resolve
the check with evidence, sync twice, and verify one original feature job. Repeat
with `enabled: false`, a missing/duplicate prerequisite and a Backlog task; each
must remain undispatched. Restart with a queued job and repeat after resolving
its prerequisite; verify its ID, candidate, PR, evidence and retry budget survive.
Record the same synthetic upstream failure twice, restart, and update its evidence;
verify one linked identity, reciprocal feature links and blocked acceptance.
Changed requirements or candidate SHA must not reuse earlier acceptance. These
local checks do not provide independent exact-commit acceptance.

## Repository coding ownership

Owner-confirmed policy: Kodi-tracked work holds its repository from coding claim
through QA, review, checks, human approval and blocked states. Merge, explicit
cancellation or confirmed PR closure releases ownership. Uncertain mutations or
running executors retain ownership until reconciled. Drafts, unstarted queued or
blocked tasks, successful learning no-ops and untracked external PRs do not hold
ownership. This does not authorize resuming paused work. Existing global stage
capacity and protected merge serialization still apply independently.

Disposable manual pilot (no runtime config or service changes): create a temporary
Store database with two Ready jobs in fictional repository `project` and a third
in `other`. Claim the first, move it through QA/review to human review, and confirm
the second cannot claim. Once stage capacity is free, confirm the `other` job can
claim despite the older waiting job. Restart Store, retain the first as blocked,
and confirm its ownership persists. Inspect CLI list's `repository_wait` and the
original board task's waiting reason. Record cancellation or reconcile a real
closed/merged disposable PR using normal lifecycle maintenance; confirm the next
same-repository job retains its ID and budgets and can claim. Repeat with an
unsettled remote mutation: terminal state alone must not release it. Never resume
paused jobs for this pilot. Automated disposable coverage is in
`tests/test_repository_serialization.py`; existing merge-maintenance regressions
cover remote lifecycle and uncertain branch updates. Independent exact-commit QA,
different-model review, GitHub checks and human approval remain separate gates.

## Background PR tracking

Publication progress automatically associates a background PR job with a board
tracking task. Regular board sync also reconciles retained PR jobs from before
this behavior was installed. The stable `kodi-internal:<job-id>` identity reuses
an existing tracking task after an interrupted response; ambiguous identities or
changed requirements fail for inspection rather than creating another task.
Descriptions include the PR, delivery state, next actor and repository ownership.
Tracking does not authorize recovery or satisfy QA, checks or human approval.

Disposable manual verification: retain an internal documentation job with an open
PR and no board ID. Sync twice and confirm one linked task in Human review when
its stored state is `human_review`. Queue another task in the same repository
and inspect its blocking PR/task reference. Use the normal PR lifecycle to merge
or close the disposable PR, or explicitly cancel the disposable job; sync again
and confirm terminal status and released repository ownership. Retry after a
lost task-create response and confirm the original tracking identity is reused.
Live retained jobs are reconciled by the operator's normal coordinator cycle;
local fixtures do not establish that a particular live PR has been reconciled.

## Approval-wait delivery reservations

Global merge/update ownership is separate from repository coding ownership and
historical maintenance evidence. An idle, open, non-draft PR awaiting current
exact-SHA human approval releases its global reservation only after the stored
candidate, remote branch and clean checkout match, acceptance remains valid,
auto-merge is explicitly absent, and no mutation intent is unresolved. Uncertain
observations retain ownership. CLI list and board progress show delivery ownership
and the wait reason separately. Existing lifecycle maintenance handles closed PRs
and failed CI; approval release does not replace it or release repository coding
ownership. Later approval uses normal head, base, acceptance and CI validation.

Manual verification in disposable state only: seed an older human-review job with
matching candidate/remote branch, valid acceptance, historical maintenance intent
and missing exact-SHA approval. Add an approved PR in another repository. Run a
maintenance tick and confirm the later PR progresses while the original retains
its PR, candidate, evidence and budgets. Inspect CLI list and board progress for
released delivery ownership and the approval wait reason. Restart and repeat;
then supply current approval and confirm normal validation resumes. Repeat with
armed auto-merge, missing auto-merge data, unresolved branch-update intent, remote
head drift and API failure: each must retain ownership and exclude another writer.
Use existing closed-PR/CI reconciliation for terminal outcomes. Never modify a live
reservation for these checks. Mocked tests are regression evidence only; independent
exact-commit QA, different-model source review, CI and human approval remain gates.

## Inspect and retire one abandoned merge reservation

Host-only recovery extends the existing `recover` command with
`--stage merge-intent --marker <evidence-id>`. Initialize the normal coordinator
host first so its delivery lock exists; preview opens that lock and the database
read-only and never creates state. Select the immutable `merge_maintenance`
evidence ID from private host state. There are no bulk selectors.

```sh
python3 -m kodi.cli --config /private/path/config.json recover preview 1 --stage merge-intent --marker 7
python3 -m kodi.cli --config /private/path/config.json recover authorize 1 --stage merge-intent --marker 7 --digest <preview-digest> --owner-reference <scoped-operator-reference>
python3 -m kodi.cli --config /private/path/config.json recover apply 1 --stage merge-intent --marker 7 --digest <preview-digest>
```

The preview reports the action, marker/candidate identity, digest, observation
time, lifecycle, armed auto-merge and merge queue membership. It omits raw
requirements, API responses and checkout paths. Authorization records the
operator reference durably and grants only that exact proposed local action.
Apply holds delivery ownership and an immediate database transaction, checks the
same identity and reads remote observations twice. Active requests, missing data,
remote drift, running execution and unsettled remote writes retain ownership.
The host lock cannot fence independent external GitHub writers: observation
changes refuse recovery; an unresolved write always needs separate reconciliation.
No remote request is cancelled, retried or created by this action.

Retirement appends release and recovery-result evidence atomically. Original
markers, jobs, candidates, checkouts, acceptance and budgets remain intact. An
abandoned blocked job remains blocked. Confirmed terminal PRs instead record the
existing done/cancelled lifecycle outcome; normal terminal reconciliation retries
its deduplicated board/notification delivery on the next tick. A deleted remote
branch is unavailable evidence and requires separate inspection. Duplicate apply
returns the durable result without releasing any newer reservation. Unrelated
work then uses the existing release-aware delivery guards and ordinary gates.

Manual verification uses disposable state and mocked GitHub observations only:
seed a blocked job with matching intent/PR/branch and explicit absent auto-merge
and queue membership. Preview and verify unchanged files/evidence; authorize its
digest and apply. Confirm one release/result pair, preserved original artifacts
and blocked state, and inactive delivery ownership. Restart and repeat apply;
confirm no second release. Add a new marker and retry the old digest; confirm the
new ownership remains active. Repeat with armed/queued requests, an API outage,
changed head/requirements/marker, a running executor, an unsettled request and a
request armed between the two apply observations: each must refuse retirement.
Simulate failure between release and result writes and confirm transaction
rollback. For a matching merged/closed PR, confirm done/cancelled reconciliation
and deduplicated terminal delivery through the normal tick. These checks are
local regression evidence; independent exact-commit QA, different-model source
review, required CI and human approval remain separate gates.

## Safe pauses and urgent recovery

Use host CLI `job-control inspect JOB` to obtain the current identity digest,
checkpoint, invocation and capacity owners, priority and wait reason. Mutations
require that digest (`--digest`) and an audit reference (`--owner-reference`).
Inspect again after each mutation; a digest is single-use because the audit
ledger changes. These commands do not activate services or interrupt them.

`job-control pause JOB` requests a pause after the running stage. Coding finishes
at its retained candidate/QA boundary; QA finishes before review; review finishes
before publication. Idle work pauses immediately. Checkpoint evidence retains
candidate, requirements, branch, task identity and attempt count. Artifacts and
attempt ledgers stay in place. Publication and in-flight merge mutations require
the existing merge-intent recovery path instead of a pause. A worker with
uncertain completion keeps its invocation and capacity reservation.

`job-control resume JOB` restores only the recorded stage after matching the
checkpoint identity and refusing uncertain execution. QA and review continue on
the retained candidate without starting the author again. Failed continuation
blocks for inspection; it does not reset budgets. Interrupted coding without a
retained stage cannot be blindly resumed. Ordinary Ready-task sync and queue
claims do not resume paused jobs.

After independently inspecting local worker termination and remote completion,
use `job-control reconcile JOB --digest DIGEST --owner-reference
remote-completion:INSPECTION_REFERENCE`. This is an explicit operator attestation
that remote requests have completed, not a timeout-based assertion. The command
requires the recorded executor process to have exited, preserves request lineage,
charges an uncertain verdict against the invalid-verdict budget, releases its
invocation/capacity reservations and leaves the job paused. It never starts work.
Missing executor identity, live execution, changed digests and publication
uncertainty fail closed. Inspect again and explicitly resume, or use scoped
`recover preview/authorize/apply` for a blocked retained candidate. Reconciliation
must not be used to interrupt an active service; service interruption still
requires separate explicit operator authorization.

`job-control prioritize JOB` marks queued recovery work for the next eligible
safe slot. Ordinary contention still waits. For a confirmed coordinator repair
whose validation is prevented by an idle blocked job, additionally pass
`--self-repair-dependency BLOCKED_JOB`. This explicitly authorizes independent
validation alongside that exact blocked identity, retaining all its evidence and
merge ownership. Changed requirements, uncertain remote mutations and active
executors refuse the exception. It grants no merge priority or approval: existing
serialized publication/merge ownership, exact-commit QA, different-model review,
GitHub checks and human approval remain required.

`list` includes operator-control details and delivery lock PID, operation, job
when applicable and wait reason. Queue dashboard projections and independent
workers run outside the delivery lock. GitHub mutation reconciliation retains
serialization; a busy lock never authorizes bypassing an existing reservation.

Repository learning collection uses a private durable inbox, with
`learning_schedule.batch_threshold` (default 5 verified findings) or
`learning_schedule.batch_seconds` (default 86400 seconds) triggering a batch on
the next collection. Both are positive integers; collection must run periodically
for cadence delivery. A single verified lesson can qualify when the cadence
expires. Collection never grants scheduling authority: operator authorization,
unchanged private-evidence digest and authoritative Ready state still apply.

Only accepted model findings with source/test fix evidence enter runnable batches.
Human feedback without that verification stays private with a skip reason. Source
identities and original evidence survive retries, deduplication and consolidation
of queued legacy learning jobs; active and handled legacy work is not reopened.
Each batch is immutable. Later findings wait in the inbox for a subsequent batch.
Empty or filtered collections create no tracking task. Curation must reject
non-reusable details and already documented guidance, combine related lessons and
replace superseded guidance. The target is 10000 UTF-8 bytes; the 12000-byte limit
is checked before learning worker dispatch and again for publication.

In a disposable queue, collect approval-only feedback twice and confirm no job or
public artifact appears. Collect one accepted source/test-resolved finding, advance
the configured cadence and collect again: exactly one batch should retain its
source identity. Repeat collection and restart the store; no duplicate task should
appear. Authorize that batch through the usual Ready workflow, and verify that
promotion still requires exact source/test excerpts and all independent gates.

With `provider_aware_review_context: true`, an operator can set `review_diff_max_chars`
in its repository entry (default 100,000, maximum 1,000,000) for compact
tool-enabled review. Set `review_context_max_chars` high enough for the complete
patch plus the review contract and QA context. Both limits reject overflow.
Compact review displays dependency gitlinks as pinned commit changes alongside
the manifest diff. The superproject does not include the dependency's source.

### Retired Gemini reviewer models

The default Antigravity reviewer is Gemini 4 Neon (Medium). If the CLI explicitly
rejects a pinned model before starting a review, Kodi tries Neon, Carbon and
Hydrogen at Medium effort in order, skipping models already rejected for that
candidate. Each attempt records the model used. Exhausting the list reports
a configuration failure. Operator-benchmarked routes keep their exact model.

Independent reviews have no shared concurrency limit. A configured reviewer can
serve multiple jobs at once. Older numeric review limits are accepted for
compatibility. Kodi tracks each job's review until completion so duplicate
requests for the same job still require reconciliation. Coding and QA retain
their configured stage and provider limits.
