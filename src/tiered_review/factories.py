"""The composition root: the one place that turns settings into connected adapters."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from tiered_review.adapters.claude_code import ClaudeCodeReviewer
from tiered_review.adapters.git import GitHead, GitHistory
from tiered_review.adapters.github import GitHubReader, GitHubReviewWriter, GitHubWriter
from tiered_review.adapters.process import AsyncioCommandRunner
from tiered_review.adapters.secrets import GitleaksScanner, remove_sensitive_files
from tiered_review.adapters.systemone import SystemOneClassifier
from tiered_review.core.commands import CommandService
from tiered_review.core.errors import Dependency
from tiered_review.core.models import Tier
from tiered_review.core.posting import PostService
from tiered_review.core.protocols import LabelEditor
from tiered_review.core.repo_config import ReviewModels
from tiered_review.core.reviewing import ReviewService
from tiered_review.core.triage import TriageService
from tiered_review.settings import (
    ClassifierSettings,
    GitHubSettings,
    PublisherSettings,
    ReviewerSettings,
)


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
        # One GitHub reader serves the pull request, repository file and comment protocols.
        yield TriageService(reader, reader, system_one, reader, own_check=own_check)


def review_service(
    settings: ReviewerSettings, models: ReviewModels, *, workdir: Path
) -> ReviewService:
    """A review service for the checkout at workdir, using the repository's models."""
    # Each runner names the tool it starts, so a failure blames the right dependency.
    reviewer_runner = AsyncioCommandRunner(dependency=Dependency.REVIEWER)
    reviewer = ClaudeCodeReviewer(
        reviewer_runner,
        workdir=workdir,
        plugin_dir=settings.plugin_dir,
        models={Tier.SIMPLE: models.simple, Tier.COMPLEX: models.complex},
        max_turns={
            Tier.SIMPLE: settings.simple_max_turns,
            Tier.COMPLEX: settings.complex_max_turns,
        },
        timeout_seconds=settings.timeout_seconds,
        claude_bin=settings.claude_bin,
    )
    scanner = GitleaksScanner(
        AsyncioCommandRunner(dependency=Dependency.SECRET_SCANNER),
        gitleaks_bin=settings.gitleaks_bin,
    )
    history = GitHistory(reviewer_runner)
    return ReviewService(
        reviewer,
        scanner,
        remove_sensitive=remove_sensitive_files,
        head_of=GitHead(reviewer_runner),
        patch_id=history.patch_id,
        is_ancestor=history.is_ancestor,
    )


@asynccontextmanager
async def post_service(
    github: GitHubSettings, publisher: PublisherSettings, *, check_name: str
) -> AsyncGenerator[PostService]:
    """Yield a post service whose HTTP clients are closed when the block exits."""
    token = github.token.get_secret_value()
    async with (
        GitHubReader.connect(token, api_url=github.api_url) as reader,
        GitHubReviewWriter.connect(
            token, author_login=publisher.app_login, api_url=github.api_url
        ) as writer,
    ):
        # One writer serves every write protocol: comment, check, review, approvals, merging
        # and labels.
        yield PostService(
            reader,
            writer,
            writer,
            writer,
            writer,
            writer,
            writer,
            writer,
            check_name=check_name,
            app_login=publisher.app_login,
        )


@asynccontextmanager
async def labeller(
    github: GitHubSettings, publisher: PublisherSettings
) -> AsyncGenerator[LabelEditor]:
    """Yield a label editor whose HTTP client is closed when the block exits."""
    async with GitHubWriter.connect(
        github.token.get_secret_value(), author_login=publisher.app_login, api_url=github.api_url
    ) as writer:
        yield writer


@asynccontextmanager
async def command_service(
    github: GitHubSettings, publisher: PublisherSettings
) -> AsyncGenerator[CommandService]:
    """Yield a command service whose HTTP client is closed when the block exits."""
    async with GitHubWriter.connect(
        github.token.get_secret_value(), author_login=publisher.app_login, api_url=github.api_url
    ) as writer:
        # One writer serves the label, comment and reaction protocols.
        yield CommandService(writer, writer, writer)
