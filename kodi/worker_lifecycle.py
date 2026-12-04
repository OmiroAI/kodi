"""Execution-local evidence used only by the current coding or QA reservation."""
from contextvars import ContextVar

# None means the operation did not report its lifecycle. False is positive
# evidence that no worker was launched, or that its synchronous run finished.
worker_active = ContextVar('worker_active', default=None)
