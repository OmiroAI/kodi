# Kodi architecture map


- Review dispatch and handoff: `kodi/coordinator.py`, `kodi/review_diff.py`, and
  `kodi/runner.py`. See [review evidence](qa-review-evidence.md) and
  `tests/test_qa_review_context.py`.
- Capacity and recovery: `kodi/capacity.py` owns reservations, `kodi/store.py`
  records invocation state, and `kodi/host_recovery.py` coordinates recovery.
  See [bounded capacity](bounded-capacity.md) and `tests/test_capacity.py`.

- Draft publication and review-comment delivery: `kodi/pr_review.py`, verified by `tests/test_pr_review.py`. See [GitHub review delivery](qa-review-evidence.md#review-on-github).

- Board selection and task intake live in `kodi/coordinator.py`. The native adapter
  in `kodi/native_board.py` stores task records locally. The HTTP adapter in
  `kodi/board.py` serves Kandev installations. See [dashboard setup](native-dashboard.md)
  and `tests/test_native_dashboard.py`.
- Workspace PR registration and validation live in `kodi/submission.py`; see
  [shared workspaces](shared-workspace.md) and `tests/test_submission.py`.
- [Workflow simplification proposal](proposals/workflow-simplification.md)
