from collections.abc import Coroutine

import httpx
import pytest

from tiered_review.adapters.retries import with_retries

REQUEST = httpx.Request("GET", "https://api.github.test/thing")


def status_error(status: int) -> httpx.HTTPStatusError:
    response = httpx.Response(status, request=REQUEST)
    return httpx.HTTPStatusError("failed", request=REQUEST, response=response)


class Flaky:
    """Raises the given error for the first `failures` calls, then answers."""

    def __init__(self, error: Exception, failures: int) -> None:
        self.error = error
        self.failures = failures
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return "answer"


async def run(call: Flaky) -> str:
    return await with_retries(call, attempts=3, initial_wait=0, max_wait=0)


@pytest.mark.parametrize(
    "error",
    [
        status_error(502),
        status_error(503),
        status_error(429),
        httpx.ConnectError("refused", request=REQUEST),
        httpx.ReadTimeout("slow", request=REQUEST),
    ],
)
async def test_a_transient_failure_is_retried_until_it_succeeds(error: Exception):
    call = Flaky(error, failures=2)

    assert await run(call) == "answer"
    assert call.calls == 3


@pytest.mark.parametrize("error", [status_error(404), status_error(401), ValueError("bug")])
async def test_a_permanent_failure_is_raised_without_retrying(error: Exception):
    call = Flaky(error, failures=1)

    with pytest.raises(type(error)):
        await run(call)
    assert call.calls == 1


async def test_the_last_error_is_raised_once_attempts_run_out():
    error = status_error(502)
    call = Flaky(error, failures=5)

    with pytest.raises(httpx.HTTPStatusError) as raised:
        await run(call)
    assert raised.value is error
    assert call.calls == 3


async def test_a_plain_function_returning_a_coroutine_is_awaited_and_retried():
    flaky = Flaky(status_error(502), failures=1)

    def start() -> Coroutine[None, None, str]:  # not async: it returns the coroutine
        return flaky()

    result = await with_retries(start, attempts=3, initial_wait=0, max_wait=0)

    assert result == "answer"
    assert flaky.calls == 2
