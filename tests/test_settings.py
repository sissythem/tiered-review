import pytest

from tiered_review.observability import LogFormat
from tiered_review.settings import (
    ClassifierSettings,
    GitHubSettings,
    LoggingSettings,
    PublisherSettings,
    ReviewerSettings,
    SettingsError,
    load_settings,
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch):
    """No tiered-review variable leaks in from the shell running the tests."""
    for name in (
        "TIERED_REVIEW_GITHUB_TOKEN",
        "TIERED_REVIEW_GITHUB_API_URL",
        "TIERED_REVIEW_GITHUB_APP_LOGIN",
        "TIERED_REVIEW_CLASSIFIER_API_KEY",
        "TIERED_REVIEW_CLASSIFIER_TIMEOUT",
        "TIERED_REVIEW_LOG_FORMAT",
        "TIERED_REVIEW_REVIEWER_PLUGIN_DIR",
    ):
        monkeypatch.delenv(name, raising=False)


def test_reads_each_area_from_its_own_prefix(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_TOKEN", "ghp-secret")
    monkeypatch.setenv("TIERED_REVIEW_CLASSIFIER_API_KEY", "or-secret")
    monkeypatch.setenv("TIERED_REVIEW_LOG_FORMAT", "json")

    github = load_settings(GitHubSettings)
    classifier = load_settings(ClassifierSettings)

    assert github.token.get_secret_value() == "ghp-secret"
    assert github.api_url == "https://api.github.com"
    assert classifier.api_key.get_secret_value() == "or-secret"
    assert classifier.model == "~typesafe/jev-latest"
    assert load_settings(LoggingSettings).format is LogFormat.JSON


@pytest.mark.parametrize(
    ("settings", "variables", "named"),
    [
        (GitHubSettings, {}, "TIERED_REVIEW_GITHUB_TOKEN: Field required"),
        (ReviewerSettings, {}, "TIERED_REVIEW_REVIEWER_PLUGIN_DIR: Field required"),
        (PublisherSettings, {}, "TIERED_REVIEW_GITHUB_APP_LOGIN: Field required"),
        (
            ClassifierSettings,
            {"TIERED_REVIEW_CLASSIFIER_API_KEY": "k", "TIERED_REVIEW_CLASSIFIER_TIMEOUT": "-1"},
            "TIERED_REVIEW_CLASSIFIER_TIMEOUT: Input should be greater than 0",
        ),
    ],
)
def test_a_missing_or_invalid_variable_is_named(
    monkeypatch: pytest.MonkeyPatch,
    settings: type[GitHubSettings | ClassifierSettings | ReviewerSettings | PublisherSettings],
    variables: dict[str, str],
    named: str,
):
    for name, value in variables.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(SettingsError) as raised:
        load_settings(settings)

    assert str(raised.value) == named
