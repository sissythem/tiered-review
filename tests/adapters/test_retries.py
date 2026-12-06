from collections.abc import Coroutine
from datetime import UTC, datetime
from email.utils import format_datetime

import httpx
import pytest

from tiered_review.adapters.retries import retry_after, with_retries
from tiered_review.adapters.retries import status_error as core_error
from tiered_review.core.errors import Dependency, RateLimitedError, UpstreamError

REQUEST = httpx.Request("GET", "https://api.github.test/thing")
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def status_error(status: int, retry_after: str | None = None) -> httpx.HTTPStatusError:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    response = httpx.Response(status, request=REQUEST, headers=headers)
    return httpx.HTTPStatusError("failed", request=REQUEST, response=response)


class Sleeps:
    """Records each wait instead of taking it."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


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


async def run_limited(call: Flaky, sleeps: Sleeps, *, cap: float = 60) -> str:
    return await with_retries(
        call,
        attempts=3,
        initial_wait=0,
        max_wait=0,
        max_rate_limit_wait=cap,
        clock=NOW.timestamp,
        sleep=sleeps,
    )


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ("7", 7.0),
        ("1.5", 1.5),
        (format_datetime(datetime(2026, 12, 6, 12, 0, 20, tzinfo=UTC), usegmt=True), 20.0),
        (format_datetime(datetime(2026, 12, 6, 11, 0, tzinfo=UTC), usegmt=True), 0.0),
        ("soon", None),
        (None, None),
    ],
    ids=["seconds", "fraction", "http-date", "past-date", "garbage", "absent"],
)
def test_retry_after_reads_seconds_or_an_http_date(header: str | None, seconds: float | None):
    response = status_error(429, header).response

    assert retry_after(response, now=NOW.timestamp()) == seconds


@pytest.mark.parametrize("status", [429, 503])
async def test_a_retry_after_longer_than_the_backoff_is_waited_for(status: int):
    sleeps = Sleeps()
    call = Flaky(status_error(status, "5"), failures=1)

    assert await run_limited(call, sleeps) == "answer"
    assert sleeps.delays == [5.0]


async def test_the_wait_never_exceeds_the_rate_limit_cap():
    sleeps = Sleeps()
    call = Flaky(status_error(429, "30"), failures=1)

    await run_limited(call, sleeps, cap=30)

    assert sleeps.delays == [30.0]


async def test_a_retry_after_beyond_the_cap_stops_at_once():
    sleeps = Sleeps()
    call = Flaky(status_error(429, "120"), failures=5)

    with pytest.raises(httpx.HTTPStatusError):
        await run_limited(call, sleeps, cap=60)

    assert call.calls == 1
    assert sleeps.delays == []


async def test_a_rate_limit_gets_four_attempts_and_a_server_error_three():
    limited, failing = Flaky(status_error(429), failures=9), Flaky(status_error(502), failures=9)

    for call in (limited, failing):
        with pytest.raises(httpx.HTTPStatusError):
            await run_limited(call, Sleeps())

    assert (limited.calls, failing.calls) == (4, 3)


async def test_a_server_error_ignores_retry_after_on_other_statuses():
    sleeps = Sleeps()
    call = Flaky(status_error(502, "50"), failures=1)

    await run_limited(call, sleeps)

    assert sleeps.delays == [0.0]


@pytest.mark.parametrize(("header", "waited"), [("12", 12.0), (None, None)])
def test_a_429_becomes_rate_limited_keeping_the_servers_wait(
    header: str | None, waited: float | None
):
    mapped = core_error(Dependency.CLASSIFIER, status_error(429, header), "/systemone")

    assert isinstance(mapped, RateLimitedError)
    assert mapped.retry_after == waited
    assert str(mapped) == "classifier: HTTP 429 on /systemone"


def test_other_statuses_stay_plain_upstream_errors():
    mapped = core_error(Dependency.CLASSIFIER, status_error(503, "12"), "/systemone")

    assert type(mapped) is UpstreamError
