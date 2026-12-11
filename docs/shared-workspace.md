# Shared development workspace

Create an operator-owned workspace outside the coordinator checkout:

```sh
python3 -m kodi.workspace --root /private/workspace sync
python3 -m kodi.workspace --root /private/workspace feedback
python3 -m kodi.workspace --root /private/workspace discover --organization ExampleOrg
```

Open that directory in your editor. Read its AGENTS.md, WORKFLOW.md and generated
repositories.json before working in repos/<repository>. Each repository has its
own development clone and instructions. Existing branches and edits survive sync;
sync adds missing clones and updates the registry without pulling or resetting
existing trees. Canonical sources and live service trees are separate.

The generated registry, feedback inbox, onboarding candidates and local editor
connection settings contain operator information. Keep the workspace private.
No historical chats or private model memories are imported.

## Submit an existing PR

PR intake uses the PR URL as the job identity and accepts requirements directly.
A linked GitHub issue is optional. The host CLI can also enqueue a coding task
directly with `enqueue --repo … --title … --requirements-file … --external-id …`.
For routine intake, dashboard Ready and Telegram confirmation create issues for you.

An author can implement and commit a change in a development clone, push an ordinary
task branch and open a PR using the authorized GitHub publisher. An existing PR
can enter Kodi without recreating it or dispatching another coding agent.
Keep a separate human approver: GitHub does not allow a PR author to self-approve.

Prepare a requirements file and a JSON author report outside the repository:

```json
{
  "summary": "Fix the reported reconnect failure.",
  "test_steps": ["Disconnect and reconnect, then confirm the session resumes."],
  "acceptance_evidence": ["The reconnect path preserves the pending message."]
}
```

From the installed coordinator on the operator host, run:

```sh
python3 -m kodi.cli --config /private/path/config.json submit-pr \
  --repo project --checkout /private/workspace/repos/project \
  --pr-url https://github.com/ExampleOrg/project/pull/17 \
  --title 'Fix reconnect failure' \
  --requirements-file /private/review/requirements.md \
  --report-file /private/review/author.json
```

The checkout must be clean, committed, on the PR's branch and match its pushed
head. The PR must be open, come from the configured repository, target `main`
and have no active native auto-merge request. Only explicitly enabled catalog
repositories are accepted. Forks, sensitive paths and symlink changes require
separate operator handling; submission does not expand worker permissions.

The host-only command takes the delivery lock, clones committed source into a
separate coordinator checkout and runs independent offline QA and source review.
Reviewer selection follows [repository policy](coding-routing.md#repository-author-selection).
An imported superprivate candidate without recorded local authorship blocks.
It posts pending acceptance before validation; existing green CI or a supplied
author report cannot substitute for coordinator-created evidence. Successful
validation updates the existing PR using a head lease, posts exact-commit
acceptance and enters the normal CI and human review flow. Rebase updates dismiss
stale approvals under the configured protection rules. Protected merges remain
serialized and revalidate the current base. Deployment remains a separate action.

Repeat the command after fixing and pushing review findings. Failed checkouts
and evidence are retained, and resubmission uses the same job and PR. A repeated
submission already waiting for CI or human review at the same accepted commit
returns its existing job without running the checks again. Submissions with a
pending merge intent require operator reconciliation rather than replacement.
The original development checkout is preserved even when the coordinator rebases
its disposable copy; fetch the updated PR branch before continuing local work.

## Automatic external PR intake

Operators can opt a repository into host-side polling. In its private catalog
entry, configure `pr_intake` with `enabled: true` and a nonempty `test_steps`
array of manual verification instructions. The repository itself must also have
`enabled: true`. Run `python3 -m kodi.cli intake-prs --repo project`, or install
the `deploy/kodi-pr-intake@.service` and `.timer` templates and enable the timer
instance for the catalog key. Adjust the service working directory to the
operator-owned installed runtime. The timer discovers PRs within about a minute
of the previous scan completing; independent acceptance can take longer.

Only open, non-draft, same-repository PRs targeting `main` are discovered. A
nonempty PR description supplies requirements as untrusted reference data;
manual steps come from the operator configuration. The existing submission
path still validates paths, head identity, independent QA/review and publication.
Existing manually submitted/native jobs are left with their current owner.
No credentials, inbound listener or GitHub Actions permissions are added.

The scan records a durable attempt before submitting, retries only known
pre-registration busy conditions and waits for a new head/requirements after
rejection. Successful submissions ignore later description edits and the
coordinator's own rebases; use a new author commit for new requirements after
acceptance. Interrupted attempts and other failures require inspection and make
the CLI exit unsuccessfully. A separate `kodi/pr-intake` commit status reports
submission, contention or failure on GitHub; its success means only that the PR
was submitted, never that independent acceptance passed. Results also include
each PR's status in stdout; inspect
the timer service journal and retained `state_dir/pr-intake` observations and
coordinator job evidence. To retry an interrupted/failed observation unchanged,
first reconcile any registered job, invocation and remote write, then archive
that PR's observation JSON outside the intake directory. Never clear a live
attempt or existing job to force a retry. Disposable clones are retained.

Automatic intake does not enable merging. Operators separately configure
`auto_merge: true` and the allowed human `reviewers`. The existing coordinator
must load that configuration; it continues to require current exact-commit
approval, independent acceptance, CI and serialized base revalidation. Enabling
or restarting an installed service remains an explicit host operator action.
Merging a repository whose main branch has a deployment workflow can release
production, so enable protected merging only with the owner's authorization.

## Onboarding

Discovery reports installation-visible and public organization repositories;
it does not grant access or enable dispatch. From the coordinator source:

```sh
python3 -m kodi.onboarding ExampleOrg/new-project --profile python \
  --reviewer maintainer --workspace /private/workspace --register --publish
```

Registration extends the private operator allowlist within the existing App
installation grant, creates a canonical clone and adds a disabled catalog entry.
It cannot grant installation access or overwrite existing activation settings.
Supported baseline profiles are python, hardware-python, astro, static and
inventory. Preparation stops for a non-main default branch or existing Kodi
onboarding files. Workflow publishing uses the operator's existing gh login;
the runtime App deliberately has no workflows-write grant.

Finish exact-commit independent QA, different-model review and CI, then obtain
human approval. Configure required check identities and CODEOWNERS, and explicitly
enable the audited runtime entry. New targets start with auto-merge disabled.
Inspect existing deployment workflows before merging onboarding changes.

## Reviewed context learning

Workers load docs/kodi-context.md as bounded repository reference material,
limited to 12,000 UTF-8 bytes. It cannot change worker capabilities.
The feedback inbox collects configured human reviewers' PR reviews and comments.
Confirm findings before adding concise reusable lessons to repository context;
never copy credentials, private operational details or raw logs into public Git.

Set learning_since in private operator configuration to an ISO UTC timestamp,
then explicitly schedule `feedback --enqueue` to propose documentation jobs for
trusted feedback on PRs merged since that cutoff. Normal QA, review, CI and human
approval still apply. Reading feedback alone does not dispatch learning jobs.

## Checkout clone deadline

Each repository catalog entry may set `clone_timeout` to an integer from 1 to
900 seconds (default 60). This bounds isolated checkout creation for coding and
workspace PR intake; it does not change worker, QA, review or merge deadlines.
A large source history can exceed the default before any coding starts.
Timed-out checkouts remain retained for inspection; increasing the deadline does
not authorize retrying an interrupted checkout or resetting recovery budgets.


For a manually reviewed protected-file change, the operator can set
`submission_design_review` in the private host catalog entry for the target
repository. Supply `pr_url`, the full `head` and current main `base` commit
IDs, and a `paths` list of exact reviewed filenames. Inspect the diff before
granting approval and remove the entry after acceptance. A changed head or
base requires fresh design review. Secret-shaped files and symlinks remain
blocked. The submission still requires independent QA, model review, CI and
human merge approval.

Changes to repository instructions (including nested `AGENTS.md` files) go
through ordinary PR review. Kodi flags the change in the published PR description
and the Telegram review request. Other protections on the same path still apply.

If submission loses admission before QA or review can finish, check the job status.
A stale submission with unchanged ownership and no outstanding capacity claim is
marked blocked with the failed stage. Inspect it before resubmitting.

If workspace submission reports that a previous stage has no recorded result, inspect the worker and its reservation before retrying. An interrupted reservation can block replay even on the first attempt.

### Repair a failed published build

When a GitHub Actions job fails on a Kodi-authored PR, Kodi can use a compiler
location or failing test name to repair the candidate. The GitHub App needs
Actions read access for job logs. The board identifies dependency rate limits, runner failures, unreadable logs, or an inconclusive diagnostic. Only a failed configured required check can trigger code repair. Unclassified failures stay available for a
same-commit CI rerun. Automatic code repair is limited to two attempts per
delivery. Each repair goes through independent QA and source review before Kodi
updates the existing PR with a lease on its recorded head.

If you have already pushed a correction to the same branch, submit the clean
checkout through the existing PR intake with the original task requirements.
Kodi can revalidate a forward update on an issue-backed task branch and retain
the original job. CI and human approval are checked against the new commit.
