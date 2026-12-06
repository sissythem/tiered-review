"""Retry policy and status-error mapping shared by the HTTP adapters."""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from email.utils import mktime_tz, parsedate_tz

import httpx
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    wait_random_exponential,
)

from tiered_review.core.errors import Dependency, RateLimitedError, UpstreamError

_SERVER_ERROR = 500
_TOO_MANY_REQUESTS = 429
_SERVICE_UNAVAILABLE = 503
# Only these statuses carry a Retry-After worth waiting for.
_HONOURS_RETRY_AFTER = frozenset({_TOO_MANY_REQUESTS, _SERVICE_UNAVAILABLE})
_SECONDS = re.compile(r"\A\d+(?:\.\d+)?\Z")

type Clock = Callable[[], float]
type Sleep = Callable[[float], Awaitable[None]]


def retry_after(response: httpx.Response, *, now: float) -> float | None:
    """Seconds the Retry-After header asks for, given as seconds or an HTTP date.

    None when the header is absent or unreadable: the caller falls back to its own backoff.
    """
    value = response.headers.get("Retry-After", "").strip()
    if _SECONDS.match(value):
        return float(value)
    parsed = parsedate_tz(value)
    if parsed is None:
        return None
    return max(0.0, mktime_tz(parsed) - now)


def status_error(dependency: Dependency, error: httpx.HTTPStatusError, path: str) -> UpstreamError:
    """The core error for a status failure. A 429 keeps the wait the server asked for."""
    status = error.response.status_code
    message = f"HTTP {status} on {path}"
    if status != _TOO_MANY_REQUESTS:
        return UpstreamError(dependency, message)
    delay = retry_after(error.response, now=time.time())
    return RateLimitedError(dependency, message, retry_after=delay)


def _status(error: BaseException | None) -> int | None:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code
    return None


def _is_transient(error: BaseException) -> bool:
    """True for failures that may pass on a second try: transport errors, 5xx and 429."""
    if isinstance(error, httpx.TransportError):
        return True
    status = _status(error)
    return status is not None and (status >= _SERVER_ERROR or status == _TOO_MANY_REQUESTS)


class _Policy:
    """Tenacity's wait and stop, sharing one reading of the server's Retry-After."""

    def __init__(  # noqa: PLR0917 - the policy is a bundle of numbers
        self,
        attempts: int,
        rate_limit_attempts: int,
        initial_wait: float,
        max_wait: float,
        max_rate_limit_wait: float,
        clock: Clock,
    ) -> None:
        self._attempts = attempts
        self._rate_limit_attempts = rate_limit_attempts
        self._backoff = wait_random_exponential(multiplier=initial_wait, max=max_wait)
        self._cap = max_rate_limit_wait
        self._clock = clock

    def _asked(self, state: RetryCallState) -> float | None:
        error = state.outcome.exception() if state.outcome is not None else None
        if not isinstance(error, httpx.HTTPStatusError):
            return None
        if error.response.status_code not in _HONOURS_RETRY_AFTER:
            return None
        return retry_after(error.response, now=self._clock())

    def wait(self, state: RetryCallState) -> float:
        backoff = self._backoff(state)
        asked = self._asked(state)
        return backoff if asked is None else min(max(asked, backoff), self._cap)

    def stop(self, state: RetryCallState) -> bool:
        error = state.outcome.exception() if state.outcome is not None else None
        limited = _status(error) == _TOO_MANY_REQUESTS
        limit = self._rate_limit_attempts if limited else self._attempts
        if state.attempt_number >= limit:
            return True
        # Sleeping less than the server asked would only earn another refusal.
        asked = self._asked(state)
        return asked is not None and asked > self._cap


async def with_retries[T](
    call: Callable[[], Awaitable[T]],
    *,
    attempts: int,
    initial_wait: float,
    max_wait: float,
    rate_limit_attempts: int = 4,
    max_rate_limit_wait: float = 60.0,
    clock: Clock = time.time,
    sleep: Sleep = asyncio.sleep,
) -> T:
    """Run the call, retrying transient failures with jittered exponential backoff.

    A 429 or 503 waits for the longer of the backoff and its Retry-After, never more than
    `max_rate_limit_wait`; a Retry-After beyond that cap stops the retries at once. A 429
    gets `rate_limit_attempts` tries, anything else `attempts`.

    Callers must only wrap idempotent calls: a retried request may already have taken effect.
    The last error is re-raised unchanged once the attempts run out.
    """
    policy = _Policy(
        attempts, rate_limit_attempts, initial_wait, max_wait, max_rate_limit_wait, clock
    )
    retrying = AsyncRetrying(
        retry=retry_if_exception(_is_transient),
        stop=policy.stop,
        wait=policy.wait,
        sleep=sleep,
        reraise=True,
    )
    # Iterating, rather than `await retrying(call)`, awaits whatever `call` returns. tenacity
    # only awaits coroutine functions, so a lambda returning a coroutine would come back
    # unawaited and the request would never run.
    async for attempt in retrying:
        with attempt:
            return await call()
    raise AssertionError("unreachable: reraise=True re-raises the last error")
