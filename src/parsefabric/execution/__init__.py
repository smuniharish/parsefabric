"""Backends that run parses on the event loop, in threads, in processes or elsewhere."""

from __future__ import annotations

from parsefabric.execution._executor import ExecutorBackend
from parsefabric.execution.async_backend import AsyncExecutionBackend
from parsefabric.execution.base import ExecutionBackend, run_request
from parsefabric.execution.process_backend import ProcessExecutionBackend
from parsefabric.execution.thread_backend import ThreadExecutionBackend

__all__ = [
    "AsyncExecutionBackend",
    "ExecutionBackend",
    "ExecutorBackend",
    "ProcessExecutionBackend",
    "ThreadExecutionBackend",
    "run_request",
]
