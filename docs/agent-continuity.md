# Kodi across conversations and coding turns

The [shared agent](../kodi/agent.py) uses the native ticket as its durable unit
of work. A Slack request identifies or starts the ticket. Its frozen requirements,
answers and existing checkout follow coding turns even when Slack is offline.
A rejected implementation can trigger [automatic continuation](operations.md#incomplete-implementations).
A linked Slack conversation can see the last incomplete attempt, limit,
observed presence of edits and continuation decision. The current ticket state
takes precedence over a previous intention to continue.

## One coding thread per ticket

For board implementation tasks using Codex, the [runner](../kodi/runner.py)
starts a native [ticket thread](../kodi/ticket_thread.py) on the first coding
turn. Subsequent coding attempts, including validated clarification answers
and QA or review repairs in the coding loop, use `codex exec resume` with
the pinned UUID. Every turn receives the current requirements and permissions.
The worker can inspect its prior work even after container replacement.
Earlier messages and tool results are historical context only. The current
ticket, checked-out files and actual checks determine what remains.

The pin is outside the worker mounts. Each job has private session and
SQLite directories beneath its job directory, bound to the repository, job,
external ID and board ID. Treat session files as sensitive worker evidence.
Retain them with the job. Do not copy them to Slack, other jobs, shared
workspace exports or Git. If a pinned rollout disappears or a thread ID
changes, stop and inspect the ticket. Never resume the most recent global
session. A failed first turn without a valid result does not establish a pin.
Timeout and transport recovery still use the existing coordinator limits.

Slack uses a separate read-only conversation session. Validated ticket
answers reach the coding thread through the board. General conversation
history, attachments, author reports, raw patches and private tool output
are not automatically copied across permission boundaries. Conversations
read approved snapshots. Only the coding turn writes the assigned checkout.
Review and QA remain independent. Human approval remains a separate gate.

## Workspace references

Optionally set top-level `agent_library` to an absolute path to a small
operator-reviewed export from the [shared workspace](shared-workspace.md).
Include AGENTS.md, WORKFLOW.md and selected portable skills and offline scripts.
Every conversation and author can read the entire export at `/kodi-library`.
Include only material suitable for every enabled project and audience.
Do not point it at the development workspace itself. Exclude private feedback,
credentials, registries, repository trees and operator tools. Keep the export
outside writable checkouts. Replace it only between runs. Omit the setting
to leave the mount disabled. A script gets only the current turn's permissions.
Project-specific lessons belong in reviewed repository documentation.
