"""Errors the core understands. Adapters translate library errors into these."""

from enum import StrEnum


class Dependency(StrEnum):
    GITHUB = "github"
    CLASSIFIER = "classifier"
    REVIEWER = "reviewer"
    SECRET_SCANNER = "secret_scanner"


class TieredReviewError(Exception):
    """Root of every error this package raises on purpose."""


class UpstreamError(TieredReviewError):
    """An external dependency failed or answered with something unusable."""

    def __init__(self, dependency: Dependency, message: str) -> None:
        super().__init__(f"{dependency}: {message}")
        self.dependency = dependency


class UpstreamTimeoutError(UpstreamError):
    """The dependency did not answer within its per-call timeout."""


class RateLimitedError(UpstreamError):
    """The dependency refused for now: a rate limit or overload that outlasted the retries."""

    def __init__(
        self, dependency: Dependency, message: str, *, retry_after: float | None = None
    ) -> None:
        super().__init__(dependency, message)
        self.retry_after = retry_after


class MalformedResponseError(UpstreamError):
    """The dependency answered, but the answer does not fit the expected shape."""


class StaleCheckoutError(TieredReviewError):
    """The checkout is not the commit triage read, so a review would judge different code."""


class InvalidConfigError(TieredReviewError):
    """The repository's configuration file is not valid YAML or does not fit the schema."""
