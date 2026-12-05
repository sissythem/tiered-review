"""Retry policy shared by the HTTP adapters."""

from collections.abc import Awaitable, Callable

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

_SERVER_ERROR = 500
_TOO_MANY_REQUESTS = 429


def _is_transient(error: BaseException) -> bool:
    """True for failures that may pass on a second try: transport errors, 5xx and 429."""
    if isinstance(error, httpx.TransportError):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status >= _SERVER_ERROR or status == _TOO_MANY_REQUESTS
    return False


async def with_retries[T](
    call: Callable[[], Awaitable[T]], *, attempts: int, initial_wait: float, max_wait: float
) -> T:
    """Run the call, retrying transient failures with jittered exponential backoff.

    Callers must only wrap idempotent calls: a retried request may already have taken effect.
    The last error is re-raised unchanged once the attempts run out.
    """
    retrying = AsyncRetrying(
        retry=retry_if_exception(_is_transient),
        stop=stop_after_attempt(attempts),
        wait=wait_random_exponential(multiplier=initial_wait, max=max_wait),
        reraise=True,
    )
    # Iterating, rather than `await retrying(call)`, awaits whatever `call` returns. tenacity
    # only awaits coroutine functions, so a lambda returning a coroutine would come back
    # unawaited and the request would never run.
    async for attempt in retrying:
        with attempt:
            return await call()
    raise AssertionError("unreachable: reraise=True re-raises the last error")
