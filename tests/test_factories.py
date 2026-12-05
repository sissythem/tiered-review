from pydantic import SecretStr

from tiered_review.core.triage import TriageService
from tiered_review.factories import triage_service
from tiered_review.settings import ClassifierSettings, GitHubSettings


async def test_connects_a_triage_service_from_the_settings():
    github = GitHubSettings(token=SecretStr("ghp-secret"))
    classifier = ClassifierSettings(api_key=SecretStr("or-secret"))

    async with triage_service(github, classifier, own_check="tiered-review") as service:
        assert isinstance(service, TriageService)
