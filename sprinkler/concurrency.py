"""Shared bounded thread pool helper for feature-level concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context

DEFAULT_PARALLEL = 8
_PARALLEL_LIMIT: ContextVar[int | None] = ContextVar(
    "sprinkler_parallel_limit", default=None)


def current_parallel(default=DEFAULT_PARALLEL):
    limit = _PARALLEL_LIMIT.get()
    return default if limit is None else limit


@contextmanager
def parallel_scope(limit):
    value = int(limit)
    if value <= 0:
        raise ValueError("parallel must be positive")
    token = _PARALLEL_LIMIT.set(value)
    try:
        yield
    finally:
        _PARALLEL_LIMIT.reset(token)


def _worker_count(item_count, workers):
    if workers is None:
        limit = current_parallel()
    else:
        limit = int(workers)
        if limit <= 0:
            raise ValueError("workers must be positive")
        scope = _PARALLEL_LIMIT.get()
        if scope is not None:
            limit = min(limit, scope)
    return max(1, min(limit, item_count))


def run_parallel(items, func, *, workers=None, label=None):
    """Run func(item) concurrently and return results in input order."""
    values = list(items)
    if not values:
        return []
    limit = _worker_count(len(values), workers)
    if limit == 1:
        return [func(item) for item in values]
    thread_prefix = "sprinkler" if label is None else f"sprinkler-{label}"
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix=thread_prefix) as pool:
        futures = [pool.submit(copy_context().run, func, item) for item in values]
        return [future.result() for future in futures]
