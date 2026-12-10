# Kodi architecture map


- [Model routing rules](coding-routing.md#which-model-handles-my-task) are enforced by
  [repository policy](../kodi/model_options.py) and [task planning](../kodi/planning.py).
  See [routing tests](../tests/test_planning.py) and [worker isolation tests](../tests/test_model_options.py).
- Coding and repair guidance lives in [delivery](../kodi/delivery.py) and the
  [runner](../kodi/runner.py) mounts the coder skill. See [coding skills and
  evidence](coding-profiles.md#coding-skills-and-evidence) and the
  [role and scope regressions](../tests/test_coding_guidance.py).
- Review dispatch and handoff: `kodi/coordinator.py`, `kodi/review_diff.py`, and
  `kodi/runner.py`. See [review evidence](qa-review-evidence.md) and
  `tests/test_qa_review_context.py`. The store tracks each job’s [finding
  reconsiderations](finding-resolution.md), covered by
  [finding resolution tests](../tests/test_finding_resolution.py).
- Capacity and recovery: `kodi/capacity.py` owns reservations, `kodi/store.py`
  records invocation state, and `kodi/host_recovery.py` coordinates recovery.
  Discarded repository ownership is checked by the store and covered in
  [discard tests](../tests/test_ticket_discard.py). See [discard and restore](native-dashboard.md#discard-and-restore).
  See [bounded capacity](bounded-capacity.md) and `tests/test_capacity.py`.

- Draft publication and review-comment delivery: `kodi/pr_review.py`, verified by `tests/test_pr_review.py`. See [GitHub review delivery](qa-review-evidence.md#review-on-github).

- Board selection and task intake live in `kodi/coordinator.py`. The native adapter
  in `kodi/native_board.py` stores task records locally. The HTTP adapter in
  `kodi/board.py` serves Kandev installations. See [dashboard setup](native-dashboard.md)
  and `tests/test_native_dashboard.py`.
- Workspace PR registration and validation live in `kodi/submission.py`; see
  [shared workspaces](shared-workspace.md) and `tests/test_submission.py`.
- [Workflow simplification proposal](proposals/workflow-simplification.md)

- The [dashboard quota cache](../kodi/dashboard_quota.py) reads weekly allowances
  through the [provider CLI probe](../kodi/quota_probe.py). See the
  [sidebar behavior](native-dashboard.md#weekly-quota) and
  [quota tests](../tests/test_dashboard_quota.py).
