# Kodi

**Kodi is a self-hosted platform for orchestrating AI-driven software development, from implementation to testing and independent code review.**

Manage your development backlog through a familiar Kanban interface, delegate implementation to coding agents, or continue developing interactively with tools like Codex and Claude Code. Either way, Kodi coordinates the testing and review of your changes before they merge.

Coding agents work in isolated environments. A dedicated QA stage runs your automated tests on an independently configured QA host and can include integration tests and separately configured physical hardware tests. Independent AI reviewers from a different model family assess the implementation against your original requirements.

You choose the models, define your QA environment, decide how much of the development process to delegate, and retain control over what gets merged.

Kodi brings structured engineering practices to agentic software development without locking you into a particular coding agent, technology stack or development workflow.

## Try the board

From a checkout with Python 3.11 or newer, run the dashboard demo:

```sh
python3 -m kodi.cli dashboard --demo
```

Open **http://127.0.0.1:8810** on the same machine and select a ticket to see its progress and evidence. The demo uses sample data and runs without provider credentials or live workers.

## Choose who writes and who reviews

A repository can use hosted models, local inference, or both. Kodi runs OpenAI models and local Qwen through the Codex CLI. For Gemini it uses Antigravity (`agy`). Both give the coding agent an isolated place to read, edit and test the code.

| If you want to… | How Kodi handles it |
| --- | --- |
| **Code with Gemini** | Gemini implements through Antigravity. Codex independently reviews the change. |
| **Use local compute alongside hosted models** | Enable planning and Astra reads the checkout first. Simple changes go to local Qwen, with Luna available as a fallback. Moderate changes go to Terra and complex ones to Sol. |
| **Keep source away from cloud models** | Mark the repository `superprivate`. Qwen implements locally and can also plan locally. Review requires a second local model family. If it is unavailable, delivery waits. |

The privacy setting governs model access. Git hosting, the board and offline QA still participate in delivery. See the [routing table](docs/coding-routing.md#which-model-handles-my-task) for model settings and fallback conditions.

## From request to merge

![GitHub, the native dashboard and optional Telegram feed Kodi’s Python coordinator and SQLite ledger. An issue goes to a Docker coding worker. An existing PR enters at offline QA. Independent source review, GitHub checks and human approval gate the protected merge.](docs/kodi-stack.svg)

**Start on the board** by choosing a repository for your card. Moving a new card to **Ready** creates a GitHub issue before coding begins. If your team already tracks work in GitHub Issues, label an issue `kodi:ready` and Kodi brings it onto the board. Its GitHub App publishes the candidate pull request. After human approval, Kodi can request a protected merge for repositories where you’ve enabled it.

**Bring your own changes** by [submitting an existing pull request](docs/shared-workspace.md#submit-an-existing-pr) for QA and independent review.

**Start from your phone** by sending the Telegram bot a message like “Make search ignore capitalization,” or by recording a voice note. Read the draft, choose its repository and tap **Create ticket** to file the issue and queue it. If Kodi needs a detail, reply to its question in the same chat.

When you’re ready to review, send `/prs`. Open the linked change, try the suggested manual checks and tap **Approve** when you’re satisfied with that commit. [Telegram setup and commands](docs/telegram-control.md)

## Run Kodi on your infrastructure

Start with the [operator guide](docs/operations.md#install-and-configure) to connect your GitHub App, build the worker images and configure an independent QA host.

- [Enable the native dashboard](docs/native-dashboard.md#activation) for your own repositories.
- [Set up a development workspace](docs/shared-workspace.md) to register repositories and submit changes.
- [Inspect model usage](docs/operations.md#usage-reporting-semantics) by task, provider or day.
- [Explore the architecture map](docs/architecture-map.md) to trace each workflow to its code and tests.

Kodi is [MIT licensed](LICENSE).
