# Kodi architecture map


- Review dispatch and handoff: `kodi/coordinator.py`, `kodi/review_diff.py`, and
  `kodi/runner.py`. See [review evidence](qa-review-evidence.md) and
  `tests/test_qa_review_context.py`.
- Capacity and recovery: `kodi/capacity.py` owns reservations, `kodi/store.py`
  records invocation state, and `kodi/host_recovery.py` coordinates recovery.
  See [bounded capacity](bounded-capacity.md) and `tests/test_capacity.py`.
