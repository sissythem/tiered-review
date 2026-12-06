from pathlib import Path

from pydantic import SecretStr

from tiered_review.adapters.github import GitHubWriter
from tiered_review.core.commands import CommandService
from tiered_review.core.posting import PostService
from tiered_review.core.repo_config import ReviewModels
from tiered_review.core.reviewing import ReviewService
from tiered_review.core.triage import TriageService
from tiered_review.factories import (
    command_service,
    labeller,
    post_service,
    review_service,
    triage_service,
)
from tiered_review.settings import (
    ClassifierSettings,
    GitHubSettings,
    PublisherSettings,
    ReviewerSettings,
)


async def test_connects_a_triage_service_from_the_settings():
    github = GitHubSettings(token=SecretStr("ghp-secret"))
    classifier = ClassifierSettings(api_key=SecretStr("or-secret"))

    async with triage_service(github, classifier, own_check="tiered-review") as service:
        assert isinstance(service, TriageService)


def test_builds_a_review_service_from_the_settings_and_the_repository_models(tmp_path: Path):
    settings = ReviewerSettings(plugin_dir=tmp_path / "plugin")

    service = review_service(settings, ReviewModels(), workdir=tmp_path)

    assert isinstance(service, ReviewService)


async def test_connects_a_post_service_from_the_settings():
    github = GitHubSettings(token=SecretStr("ghp-secret"))
    publisher = PublisherSettings(app_login="my-app[bot]")

    async with post_service(github, publisher, check_name="tiered-review") as service:
        assert isinstance(service, PostService)


async def test_connects_a_labeller_from_the_settings():
    github = GitHubSettings(token=SecretStr("ghp-secret"))
    publisher = PublisherSettings(app_login="my-app[bot]")

    async with labeller(github, publisher) as labels:
        assert isinstance(labels, GitHubWriter)


async def test_connects_a_command_service_from_the_settings():
    github = GitHubSettings(token=SecretStr("ghp-secret"))
    publisher = PublisherSettings(app_login="my-app[bot]")

    async with command_service(github, publisher) as service:
        assert isinstance(service, CommandService)
