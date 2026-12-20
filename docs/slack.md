# Talking to Kodi in Slack

Kodi investigates approved source exports and continues engineering work through
[the same ticket](agent-continuity.md). The existing coordinator runs independently when chat is offline.
Use the native board. GitHub Issues intake and automatic issue creation are
removed. Existing jobs retain their identities. Reconcile pending legacy
submissions before switching versions.

## Conversations

Mention the bot in a permitted channel or start a direct conversation.
Reply in the original thread for follow-ups. Unmentioned replies expire
after 24 hours of inactivity. Mention Kodi again to resume that thread.
A new root starts a new session. Use `status TICKET_ID` to watch the same
work elsewhere without transferring chat history. Use the board UUID, job number such as `#42`, or draft reference such as `D-abc12345`.
That lookup does not call a model. Routine status changes edit one message.
The gateway posts questions, blockers, completion and review separately.
Routine progress goes only to linked threads. Owner alerts can also cover
unlinked tasks.

### Inspecting work through Kodi Engine

Ask Kodi why a ticket is waiting. The conversation can request a current
board observation and follow one dependency in the same Slack session.
Each observation can include the stage, attempt and budget, last checkpoint,
repository blocker, PR, current commit and recorded QA status for that commit.
Kodi checks the channel scope before returning each observation. A repeated
lookup or third inspection ends the exchange without a write.

A request can perform at most one action under the original sender's permissions.
Inspection alone never authorizes a write. Name a ticket by its board ID or
displayed reference when starting it outside a linked conversation. Kodi reads
back the stage after an action and watches the ticket for later changes.
A matching existing draft can still be in Backlog. Inspect the receipt before
assuming a coding job started.

### Private blocker alerts

Set `owner_alerts` to true in the Slack policy to DM the configured approver
about blocked jobs and unanswered questions, including work started outside
Slack. Only enabled, non-superprivate projects in the approver's DM scope
qualify. Existing blockers are included on the first scan. Paused jobs are
excluded. A failed or ambiguous delivery is reserved for manual inspection
to avoid duplicate notifications.

Reply in the alert thread from the approver's Slack account. Use
`Answer: your response` for the current clarification.
Technical alerts report the next step without a continue/hold vote.
Ask follow-up questions in the alert thread. The conversation receives
the current ticket, scoped dependencies, sanitized failure details and
remaining recovery options. Its generated plan cannot mutate the ticket.
The native owner can explicitly request `unblock #42`, `retry #42` or
`continue #42` in scope, or `retry` in a current technical alert thread.
In a current alert, “Unblock please” also works. In an active conversation
with one watched ticket, the owner who established the watch can say
`retry it`. A successful return to the queue also registers a watch in the
requesting thread. An inspected tracked patch can continue within budget
when the Engine accepts the recovery. Guided diagnosis and additional
attempt grants remain host operations. Eligible cases include
a confirmed coding timeout with retained work and an available extension,
a first unimplemented attempt with a verified clean checkout, a stalled legacy
Codex ticket eligible for [its first persistent session](operations.md#incomplete-implementations),
or an idle
PR previously verified for human review. For the PR, the gateway checks
the current head, base, review decision and independent gates again before
restoring human review. It never retries a push or merge. An ambiguous worker
exit or unresolved merge still requires operator reconciliation.

PR alerts distinguish recorded acceptance and historical GitHub checks
from live approval. Ask for the evidence using the ticket number or reply
in the original alert thread. Raw worker output stays private.
Stale alerts, bot and API messages cannot trigger recovery. These commands
never authorize a PR.

Kodi can [continue an incomplete implementation](operations.md#incomplete-implementations)
in the same checkout within the remaining attempt budget. After the first
correction, further attempts require a new observed Git state. A bare blocked
label with behavioral evidence requires fresh edits even on the first attempt. Structured
blockers and permission requests stop automatic continuation. Each candidate
still needs independent checks and human approval.

Ask an open question to investigate. Start an execution instruction with
“fix”, “implement”, “start”, “execute” or “build”. Use “create” or “draft”
for Backlog. Include the exact repository key when multiple projects are
available. Name an existing ticket ID when starting, pausing, resuming or
prioritizing outside its thread. Answer the latest clarification in the
linked thread. Keep change requests on GitHub. Use the Approve button only
after inspecting the candidate and manual tests. Cards expire after 24 hours.
A message saying approve has no authority. Verify any uncertain result on
GitHub before retrying. Done does not prove deployment.

Inputs can include up to four Slack-hosted PNG, JPEG, Markdown or plain-text
files of at most 5 MB each. File contents can reach the approved inference
provider. Summarized requirements and validated clarification answers reach the coding
thread. General Slack history stays outside the author session. Never include
secrets. Repository documentation remains the durable technical reference.

## Global Slack reply preferences

Set `soul_editor` in the private Slack policy to the verified approver's
Slack user ID. That one user must also have DM access. Without a matching
editor, preferences are disabled. Send native messages in a DM, mention
Kodi in an approved channel, or reply in an active Kodi thread.

- `Remember: Lead with blockers and decisions.` or `SOUL: Keep summaries under 100 words.` adds one default.
- `soul show` lists the current defaults in the owner's DM only.
- `soul undo` removes the most recently added default.

Use a single plain-text line without sensitive information. Preferences
are sent to the configured model for *every* Slack conversation, including
other users and agents. They guide generated replies and do not change
deterministic messages, permissions, worker instructions or approval rules.
The gateway stores SOUL.md under the private state directory, scoped to
workspace, app and owner. It reads the latest version on each model turn.
Commands use no model and cannot be sent through an app or another agent.

## How Kodi writes updates

[Slack agent instructions](../kodi/slack_agent/AGENTS.md) define the reply
style. The Codex client loads the reviewed file when the gateway starts.
Project files are context for the task and cannot override these instructions.
Restart the gateway after installing an updated guide.

The gateway supplies the current scoped ticket index, stage counts and
completions observed over the last seven days in UTC. A completion requires
a recorded Done transition. Historical jobs without that evidence are
counted separately. A later edit never counts as completion.

Set `dashboard_url` in the Slack policy to the HTTPS root of the native
dashboard, or use the Engine's `public_url`. Keep credentials and query
parameters out of the URL. The gateway builds links from scoped board IDs.
The dashboard opens the ticket after normal authentication. Draft links
stay valid when Kodi Engine assigns a job number.

## Optional gateway

Install the slack extra and run
`python -m kodi.slack ENGINE_CONFIG.json SLACK_POLICY.json` as the operator.
Use Socket Mode with connections:write, interaction events, app_mention,
message.im, message.channels and message.groups. Grant app_mentions:read,
chat:write, users:read, files:read, im:history, channels:history, groups:history,
channels:read and groups:read. Supply KODI_SLACK_BOT_TOKEN and
KODI_SLACK_APP_TOKEN through private service configuration.
Set KODI_CHAT_KEY only for a keyed Responses endpoint.
The official Python Slack SDK acknowledges events after recording admitted work.
Keep Telegram enabled during transition. Set telegram.enabled and top-level
telegram_notifications to false to turn off polling and automatic Telegram notifications.

The separate policy contains team, app, bot and approver Slack IDs, github_approver,
humans mapping user IDs to DM repository lists, channels mapping IDs to exact
members and repos arrays, and peers mapping user IDs to bot, app and channels.
Use empty read_apps unless specific API-authored read-only requests are approved.
Use only internal channels. Choose a membership policy per channel.

- For a fixed audience, list the exact `members` including Kodi (up to 200).
  The sender must also be in `humans` or be an authorized peer.
- To manage access in Slack, use `{"membership":"live","repos":["demo"]}`
  under the approved channel ID instead of `members`. Every current human
  workspace member in that channel can request
  work for those repositories. Use a private channel when invitations control
  access. Members can see channel history and continue existing threads.
  Removing a member stops new requests and updates for their watches. It
  does not retract messages or cancel work already queued.

Channel membership grants neither DM access nor approval rights. The mapped
Slack approver still needs repository authorization. Other authorized reviewers
approve directly on GitHub under the repository's existing rules.

Native bot admission requires an explicit mention, a matching identity tuple and a verified Slack profile.
Allow at most two peer turns before a human intervenes.

Set image to a trusted pinned image with Codex App Server on PATH. Set network
to a dedicated proxy-only network, model and responses_url to the approved
Responses endpoint, session_home to a private directory, and snapshots to a
map of repository keys to reviewed, read-only source export directories.
Use a narrowly scoped inference credential. Exclude credentials, private
runtime state, repository metadata and unsafe links from snapshots. Refresh
them after merges. Do not expose local-only repositories to chat. Optional
status_export uses path and repos to atomically publish selected ticket metadata
for a read-only consumer. Protect titles and links as private material.

## Failure and recovery

One gateway owns the Slack lock. Turns are serialized and bounded to four
minutes. The separate slack.sqlite journal tracks event identities, session
pointers, watches and one-use review actions. Pending events resume on restart.
Inspect uncertain events and sending receipts against their target before
retrying. Never automatically repeat an ambiguous write. If permissions change,
stop the gateway, review subscriptions and revoke obsolete access before restart.
Keep the state directory private. Stop the gateway independently to roll back.
Reverting Engine intake also restores legacy issue behavior.

Run `python3 -m unittest discover -s tests -p test_slack.py` with synthetic
events first. Test membership changes, head changes, restarts and delayed
delivery in a dedicated lab before admitting project data.

### Offline model transport and smoke test

For a dedicated local Responses API bridge, set responses_socket to its
absolute Unix socket path. This selects loopback forwarding inside a
network-disabled container. The bridge must implement /v1/responses and
enforce model access. Do not mount an administrative or general proxy socket.
No KODI_CHAT_KEY, network or responses_url setting is used in this mode.
The pinned local image must include socat and Codex App Server.

Run the following from the source root with an approved local worker image.
The test starts two temporary containers, uses a synthetic Responses server
and simulated Slack events, and checks thread resumption and native queue
admission. It does not use a live model, production ledger or Slack tokens.

```sh
KODI_OFFLINE_IMAGE=your-local-image python3 -m unittest discover -s tests -p test_slack.py -k offline
```

### Dedicated Codex sign-in

Set chatgpt_home to a separately provisioned Codex login directory and
egress_socket to the worker image's restricted CONNECT socket. Omit
responses_url and responses_socket. The image must support device login and
the proxy entrypoint. Keep this login separate from other Codex clients.
No API key is passed. A missing or incompatible account stops the turn
before thread creation. Session files are mounted per thread. Shell tools
are disabled in this mode.

Slack admission is independent of the inference login. The same channel,
DM, peer and approval rules apply across backends. All admitted turns use
the configured account's quota. Check that the account permits the intended
use before enabling a channel. Test with synthetic data first.
