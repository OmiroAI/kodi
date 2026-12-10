# Kodi

Give Kodi a GitHub issue and it brings back a pull request with a patch, independent test results, a source review and manual checks for the human reviewer. You can also bring an existing PR through the same checks. Each result belongs to a specific commit, so changing the patch means validating the new head.

![Kodi delivery architecture. The native dashboard, GitHub and optional Telegram feed a Python coordinator backed by SQLite. It runs Docker workers through Codex or Antigravity, sends the candidate to offline QA and independent review, and uses a GitHub App to publish for CI and human approval.](docs/kodi-stack.svg)

## Choose where the models run

Kodi separates the **harness** that gives a model access to the checkout from the **provider** that runs inference. The Codex CLI can call a hosted OpenAI model or reach a local Qwen server through a dedicated socket. Antigravity (`agy`) runs Gemini. Repository settings determine which paths are available.

| Workflow | What one task looks like |
| --- | --- |
| Hosted | Gemini implements a change through Antigravity. Codex reviews the candidate independently. |
| Hybrid | With planning enabled, Astra inspects the checkout read-only. A simple task goes to local Qwen, with Luna available as a fallback. Moderate and complex tasks go to Terra and Sol. |
| Local inference | Mark the repository `superprivate`. Qwen can plan and implement locally, and a separately configured local model family reviews. If local review is unavailable, delivery waits. |

The privacy setting covers model access. The board, Git hosting and independent QA remain part of delivery. See the [routing table and fallback rules](docs/coding-routing.md#which-model-handles-my-task).

## Try the dashboard

From a checkout with Python 3.11 or newer, run:

```sh
python3 -m kodi.cli dashboard --demo
```

Open **http://127.0.0.1:8810** on the same machine. The demo uses a temporary fictional ledger, so you can explore the board, task details and usage without connecting accounts or starting workers.

For live work, select a repository on the native board, write the expected outcome and move the draft to **Ready**. You can also label a GitHub issue `kodi:ready` or submit an existing workspace PR. Kodi coordinates the workers and records evidence. The GitHub App publishes candidate changes, GitHub runs required checks, and a human reviews the exact head. Only explicitly enabled repositories enter protected auto-merge.

## Use Telegram from your phone

In your private chat with the configured bot, send a request such as **“Make the search box ignore capitalization”** or record a voice note. Kodi shows a draft or transcript. Pick the repository, check the wording and tap **Create ticket**. If Kodi asks a follow-up, reply to that message to keep the answer on the same ticket.

Send `/prs` to see changes waiting for you. Open the PR, read the summary, try the manual checks and tap **Approve** when you're satisfied with that commit. See [Telegram setup, commands and approval permissions](docs/telegram-control.md).

## Set up your own installation

| I want to… | Start here |
| --- | --- |
| Connect GitHub, build worker images and configure the QA host | [Operator guide](docs/operations.md#install-and-configure) |
| Enable the private dashboard or import an existing board | [Native dashboard](docs/native-dashboard.md#activation) |
| Register a repository or submit a PR from my checkout | [Shared development workspace](docs/shared-workspace.md) |
| See which model ran and how many tokens it used | [Usage reporting](docs/operations.md#usage-reporting-semantics) |
| Trace a workflow to its code and tests | [Architecture map](docs/architecture-map.md) |

Kodi is [MIT licensed](LICENSE).
