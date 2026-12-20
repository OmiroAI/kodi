# Coding profile routing

## Which model handles my task?

The operator enables the planning route once with `task_planning_enabled: true`.
The planner inspects the checkout read-only, writes a plan, and labels the task
simple, moderate, or complex. The implementation worker receives that plan.

| Repository setting | Planner | Simple task | Moderate task | Complex task | Independent review |
| --- | --- | --- | --- | --- | --- |
| Codex (the default) | Astra, high effort | Local Qwen, low effort; Luna fallback | Terra | Sol or configured top model | Codex after Qwen; configured reviewer after an OpenAI author |
| `superprivate: true` | Local Qwen, high effort | Local Qwen, low | Local Qwen, high | Local Qwen, xhigh | Separate local model family |
| `coding_provider: antigravity` | No separate planner | Gemini via `agy` | Gemini via `agy` | Gemini or configured top model | Codex |

- **Complexity.** A mechanical edit is simple. A bounded behavior change is
  moderate. Cross-component, concurrency-sensitive, security-sensitive, or
  ambiguous work is complex. The planner proposes the tier. The Codex risk checks below can raise it. Operator configuration
  supplies the exact implementation models in `coding_routing.profiles` under
  `Luna`, `Terra`, and `Sol`. The planner defaults to `gpt-6-astra`. Set the top-level
  `codex_planner_model` to `gpt-6.3-astra` to select the newer planner.
- **Fallback.** On the cloud-permitted simple route, an absent local endpoint
  selects Luna. A finished local worker failure can hand off to Luna when the
  checkout is clean and no capacity reservation remains. Partial edits or
  uncertain execution block the handoff. A successful selection sticks for repairs.
- **Privacy.** The repository's `superprivate` flag takes precedence. Source,
  planning, implementation and model review stay on local inference endpoints.
  If local inference is unavailable, the job blocks. Local harnesses use
  `codex exec` over a dedicated socket. Local tier names refer to task complexity;
  the three backend reasoning-effort values are `low`, `high`, and `xhigh`.
- **Acceptance.** A plan or author report cannot approve a change. Independent
  exact-commit QA, different-family review and human approval still apply.

The [repository settings below](#repository-author-selection) cover the local
sockets and model pins. With planning disabled, Codex follows the existing
profile and triage settings described below.

## Which model writes the most complex changes?

The repository selects its coding provider first. Optionally configure a
highest tier for each provider in the private operator configuration.

```json
{
  "top_coding_profiles": {
    "codex": {"model": "gpt-6.3-astra", "effort": "medium"},
    "antigravity": {"model": "gemini-4-neon-high"}
  }
}
```

The same rule applies to active Codex triage, Codex planning and Gemini
authoring. Three or more distinct signals from concurrency, sensitivity,
state, recovery, ordering and transfer select the highest tier. Combining
sensitivity and concurrency also qualifies. For example, ordered uploads
with offline retries have three signals. A single concurrency requirement
uses the normal complex tier. This is a heuristic. Inspect the recorded
signals and verify each model against the provider before enabling it.

Astra 6.3 can write code while a different Astra model plans. Selecting the
same model for both roles fails validation. Gemini uses the existing
Antigravity harness with the configured Gemini model and no Codex triage
call. An eligible implementation failure can promote a regular Gemini job on
its next attempt. Codex still reviews Gemini work. Omitting a provider pin
keeps its existing tiers. Superprivate repositories always stay local.

## Codex triage without planning

Routing defaults off and uses the existing Codex login, worker image and proxy.
Private operator config may set `coding_routing` with `mode` (`off`, `shadow`,
`active`), `profiles`, `default` (`Sol`), `timeout` (1–120 seconds, default 30),
and `context_chars` (1–32000 characters, default 16000). Profiles must contain
exactly `Sol`, `Terra`, `Luna`, each with an exact provider `model` identifier
and `effort` (`low`, `medium`, `high`, `xhigh`). No model IDs or credentials are
implicitly installed. The configured Sol profile is the conservative default.
Off preserves the prior provider configuration. Shadow codes with Sol while
recording Luna's recommendation; active applies a validated route. Reviewer
selection and all protected-path and exact-commit acceptance gates remain intact.

Triage has a read-only source mount, bounded requirements/reference input and a
short independent runtime limit. It may inspect source through read-only tools.
Uncertain, invalid and unavailable results fall back once. Validated missing
business requirements block coding. Decisions, including failed triage and
escalation evidence, use the existing durable evidence store. Input, policy,
configuration or base changes invalidate reuse. Interrupted checkouts still
require operator inspection; this feature does not automatically resume them.
Concurrent, sensitive and stateful work goes to Sol even for a short ticket.
Two combined signals among recovery, ordering and transfer also select Sol.
For example, retrying uploads while preserving order is complex. These rules
apply to active triage and cloud planning. Review the recorded signals when
a keyword overestimates the work.

A correctable incomplete report with a continuation checkpoint, a substantive
QA test failure or a concrete blocking review finding escalates a
lower profile once on the next existing coding attempt, retaining its checkout
and budgets. Operational and ambiguous feedback leaves the profile unchanged.
QA escalation requires exit code 1 and a test-failure diagnostic; missing exit
status, container launch failures and timeouts do not qualify. Worker launch, transport,
authentication and quota failures never cause capability escalation. Recovery
uses Sol. Triage ledger rows use phase `triage`; legacy accounting exports map
unrecognized phases to `unknown` while retaining measured usage and time.

## Disposable live pilot

Use an isolated, disposable repository and private state/config with existing
operator credentials. Do not enable production routing. Prepare three synthetic
tickets: an explicit mechanical rename, a bounded implementation using an
existing pattern, and a cross-component stateful change. Add a ticket missing
business requirements. Record the requirements and base SHA, then run each
representative task separately with each configured profile in disposable state.
Run shadow and active routing separately, inspecting routing evidence before
coding and the applied-model task description afterward. Verify read-only triage
mounts and that the clarification ticket blocks. Do not publish or merge pilots.

For every task/profile record completion, elapsed time, measured input/output
usage (unknown when unavailable), retries, QA/review results and minutes of human
repair. Compare outcomes on identical requirements/base, retaining failures and
uncertainty rather than inferring model performance from names. Use these results
to evaluate the initial rules. Live model calls are never unit-test dependencies.
Independent exact-commit QA, different-model review, required GitHub checks and
human approval apply to each delivery candidate.

## Repository author selection

In the private operator catalog, set a repository's `coding_provider` to
`antigravity` to author changes with the configured `antigravity_model`.
Kodi records the author provider before coding and sends Gemini-authored work
to a read-only Codex reviewer. Omitting the setting keeps Codex authoring.
Author retries, report repairs and base-conflict repairs use the same provider.
If capacity limits are enabled, include the chosen coding provider in
`capacity.providers`. Codex profile triage applies only to Codex authors.

A repository with boolean `superprivate: true` always uses local Qwen.
Set `local_qwen_model` to the exact served Qwen 4 model identifier and
`local_qwen_socket` to an absolute Unix socket path on the Docker host.
The operator supplies a dedicated bridge to the local inference service.
It must expose only that service's OpenAI-compatible Responses API under
`/v1`, with streaming and tool calls. Keep authentication on the bridge.
Do not use a general-purpose proxy or an upstream with cloud fallback.
The worker runs the Codex CLI as a client in a network-isolated container
with a fresh home and only the selected inference socket. Repository content
is excluded from cloud intake and triage. If essential input is missing,
resolve the blocked job manually.

Private review requires a separate locally served model. Configure
`local_review_socket`, `local_review_model` and the served model's actual
`local_review_family` (`llama`, `mistral` or `gemma`). Until an independent
local reviewer is configured, review blocks. Imported private submissions
without recorded local authorship also block. The privacy setting governs
model access. Kodi's existing board, Git hosting and offline QA still apply.

Repository policy and retained author identity live in `kodi/model_options.py`.
Worker isolation is implemented in `kodi/runner.py` and covered by
`tests/test_model_options.py`.
