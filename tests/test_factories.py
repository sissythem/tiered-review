from pathlib import Path

from pydantic import SecretStr

from tiered_review.core.repo_config import ReviewModels
from tiered_review.core.reviewing import ReviewService
from tiered_review.core.triage import TriageService
from tiered_review.factories import review_service, triage_service
from tiered_review.settings import ClassifierSettings, GitHubSettings, ReviewerSettings


async def test_connects_a_triage_service_from_the_settings():
    github = GitHubSettings(token=SecretStr("ghp-secret"))
    classifier = ClassifierSettings(api_key=SecretStr("or-secret"))

    async with triage_service(github, classifier, own_check="tiered-review") as service:
        assert isinstance(service, TriageService)


def test_builds_a_review_service_from_the_settings_and_the_repository_models(tmp_path: Path):
    settings = ReviewerSettings(plugin_dir=tmp_path / "plugin")

    service = review_service(settings, ReviewModels(), workdir=tmp_path)

    assert isinstance(service, ReviewService)
