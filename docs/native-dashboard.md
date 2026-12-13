# Native Kodi dashboard

Select `"board_backend": "native"` as in the [example configuration](../examples/config.json).
Kodi serves a buildless HTML/CSS/JavaScript interface from Python. The board
uses the SQLite ledger, scheduler and acceptance gates. Drafts,
filters, blockers, evidence, capacity and usage are native views. Event and quota
timestamps use the viewer’s browser time zone, and the usage chart groups runs by
local calendar day. Stored timestamps and elapsed durations are unchanged. Ticket descriptions display Markdown, including lists, links and emphasis. Raw HTML is displayed as text, unsafe link schemes are rejected, and images are not loaded. Scope edits are audited; active work needs a follow-up.

For accepted native tasks, worker admission reads the job stage and scope from the ledger.
The card remains the input for unsubmitted drafts. Use job controls to pause or resume accepted work.

## Preview

`python3 -m kodi.cli dashboard --demo` creates a disposable fictional ledger,
reads no operator config and starts no workers. Loopback is the default; select a
private address with `--host`.

## Activation

For a fresh installation, the native board initializes its workflow and repository IDs from the catalog.

**Migrating an existing external board.** Omitting `board_backend` selects the historical Kandev HTTP adapter. Back up config/ledger and inspect task identities. After separately authorized
maintenance and worker completion, `dashboard-import` previews the snapshot;
`dashboard-import --apply` preserves IDs/jobs/usage and refuses active claims or
divergent native work. It never switches or stops services. Select the native
backend with the same `state_dir` and catalog.

Set `KODI_DASHBOARD_TOKEN` outside Git (32+ characters), then configure
`dashboard: {"enabled": true, "host": "127.0.0.1", "port": 8810}` to embed in `serve`.
Use private TLS/authenticated access. Service changes need separate approval.

APIs require `X-Kodi-Token` or Bearer auth. Browser tokens stay in tab memory.
Cross-origin writes fail; static routes are allowlisted. Controls cannot invent
acceptance, grant permissions, or reset recovery budgets.

Verification: run unittests, the privacy checker, and desktop/mobile draft,
filter, checkpoint and stats checks. Human UI approval remains separate.

## Discard and restore

Open any ticket and choose **Discard ticket**. **Show discarded** reveals the
Discarded lane (also in list view); open the retained ticket and choose **Restore
ticket**. Discard and restore retain descriptions, candidate/branch identity,
attempt budgets, evidence, history and linked PRs. Discarded tickets cannot be
edited or moved to Ready. Drafts restore to their previous stage.

Discard fences active workers immediately without claiming that remote work has
stopped. Restore refuses running or uncertain execution/capacity; use the existing
host job-control inspection and scoped remote-completion reconciliation after
independently verifying completion. Restored QA/review checkpoints require explicit
Resume. Interrupted coding/publication/base updates restore as Blocked for normal
retained-candidate recovery. Acceptance and human approval gates remain unchanged.

Once a discarded ticket’s worker and capacity have been released and its merge operations settled, another ticket can start in the same repository. Restore previously started work after the new owner releases the repository.

Existing auto-merge requests are disabled and queued PRs removed before restoration.
If remote cancellation cannot be verified, the ticket stays discarded with an
explicit error; **Retry merge cancellation** retries verification. Already completed
remote merges cannot be undone. Unresolved mutation reservations remain serialized
and require the existing merge-intent recovery rather than being silently released.

Manual verification in a disposable queue: discard a draft, Ready task, active
worker and PR-review ticket. Check default hiding, Show discarded and list view;
restore and compare the content, evidence and PR link. Confirm a discarded Ready
task never starts, a stale worker cannot advance, and uncertain execution prevents
restoration. Restore QA/review and explicitly Resume; verify the retained candidate
and unchanged attempts. Simulate remote API failure and confirm the visible retry
error and blocked restore, then retry with absent remote merge/queue requests.

## Weekly quota

The sidebar shows the percentage of the seven-day allowance remaining for the
Codex coder and the configured primary Antigravity reviewer (shared Gemini weekly
bucket). On narrow screens the figures appear beneath navigation. The dashboard
requests them after the first authenticated board load. The eight-second board
refresh does not recheck quotas. Reload the page for another reading. Tabs on the
same dashboard server share a ten-minute cache, including unavailable readings.

The authenticated `GET /api/quota` uses the configured worker image, the existing
provider logins and the worker egress proxy. It reads Codex account rate limits
and Antigravity’s built-in `/usage` command (CLI 1.1.11 or newer) without
starting a model turn. The time shown is when the dashboard checked the providers.
A missing weekly window, unavailable login, unsupported reviewer or failed lookup
shows **Unavailable** for that role. The Stats view continues to report measured
job activity independently. Demo mode uses fictional allowances.
