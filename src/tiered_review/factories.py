"""The composition root: the one place that turns settings into connected adapters."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from tiered_review.adapters.github.reader import GitHubReader
from tiered_review.adapters.systemone import SystemOneClassifier
from tiered_review.core.triage import TriageService
from tiered_review.settings import ClassifierSettings, GitHubSettings


@asynccontextmanager
async def triage_service(
    github: GitHubSettings, classifier: ClassifierSettings, *, own_check: str
) -> AsyncGenerator[TriageService]:
    """Yield a triage service whose HTTP clients are closed when the block exits."""
    async with (
        GitHubReader.connect(github.token.get_secret_value(), api_url=github.api_url) as reader,
        SystemOneClassifier.connect(
            classifier.api_key.get_secret_value(),
            model=classifier.model,
            base_url=classifier.base_url,
            timeout=classifier.timeout,
        ) as system_one,
    ):
        # One GitHub reader serves both the pull request and the repository file protocols.
        yield TriageService(reader, reader, system_one, own_check=own_check)
