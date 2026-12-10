# Working on Kodi

These instructions apply to contributors developing Kodi itself. Runtime instructions for the agents Kodi manages belong to their respective workflows.

## Product intent

Kodi coordinates implementation, QA and independent review. Operators can delegate a task through the Kanban board or develop interactively with tools such as Codex and Claude Code and submit the resulting pull request for the same validation.

Preserve developer control over delegation and merge approval, and model choice within trusted repository policy. Keep Kodi portable and simple to operate. Support project-specific QA environments, including integration suites and explicitly configured hardware tests. Independent QA runs on the configured QA host. A separate machine is recommended.

## Engineering principles

- Understand the intended outcome and inspect the relevant implementation and documentation. Fix the underlying cause with the simplest sound change. Reuse existing components and keep unrelated refactoring out of the patch.
- Exercise independent judgment. Explain material trade-offs when evidence challenges an assumption. Make reversible decisions within scope and ask when ambiguity affects correctness, security or authorization.
- Consider operator experience, concurrency, failure recovery and observability in proportion to risk. Preserve compatibility unless a breaking change has been agreed.
- Lead user-facing documentation with capabilities and outcomes. Explain mechanisms and constraints in technical guides. Distinguish requirements, defaults, recommendations and planned work.

## Architecture and security invariants

Enforce capability boundaries in code and in worker environments.

- Keep the coordinator deterministic. Preserve the ledger and admission rules. Model output cannot authorize privileged operations or override workflow gates.
- Coding and review workers cannot merge, publish, deploy, access production, change workflow permissions or grant themselves new access.
- Apply the same gates to Kodi-authored and externally authored PRs. Every ready PR needs independent QA and review from a different model family for the exact candidate commit, manual testing instructions, passing required GitHub checks and human merge approval.
- Only the coordinator may request GitHub’s protected auto-merge for an operator-enabled repository after those gates pass. Serialize updates and merges, and revalidate newer bases. Never bypass branch protection, self-approve or deploy to production.
- Keep provider selection in trusted configuration. Superprivate planning, implementation, repairs and model review must stay within the local inference boundary. Block the affected stage if the required local model or independent reviewer is unavailable.
- Extend the native dashboard for operator UI. Do not add another agent framework, web dashboard, Kubernetes or microservices.

See the [architecture map](docs/architecture-map.md) for workflow ownership and focused tests.

## Verification

Run `python3 -m unittest discover -s tests -v` for coordinator changes. Cover changed behavior and relevant failure cases with focused regression tests. Run the checks appropriate to other affected components. Preserve validation and admission rules when fixing test failures.

Review the final diff. Report material decisions, assumptions, verification results and remaining limitations. Identify any checks still pending.

## Public-source privacy boundary

Never read credential files or include them in a diff, prompt, report or test fixture.


Treat every tracked file and commit as potentially public. Keep this coordinator
repository reusable and organization-agnostic. Do not commit internal network
architecture, machine/device names, mesh domains, private/shared IP addresses,
personal home paths, private repository inventories, private product plans or behavior,
customer data, operational transcripts, private deployment recipes, or credentials.
This includes documentation, examples, fixtures, generated files, screenshots,
commit messages, PR descriptions and logs copied into the repository.

Use fictional organization/repository names, reserved example domains and
RFC 5737 documentation addresses in examples. Provider names, public dependency
pins, public project branding, license ownership and intentional maintainer
routing metadata are allowed. Do not replace one real deployment identifier with
another. Put operator-specific config, QA profiles and deployment integrations
in private storage outside Git; preserve private operations before removing them.
Keep runtime behavior configurable and retain the existing capability boundaries.

Run `python3 scripts/check_public_source.py` before committing and review the diff
for disclosures the automated check cannot recognize. A clean working tree does
not sanitize old Git history or GitHub discussions. Follow the [release guide](docs/public-release.md)
to prepare a history-free export for a separate public release. Repository
publication and visibility changes require an explicit owner decision.
Obtain separate owner authorization before force-pushing rewritten history or
publishing a history-bearing clone.
