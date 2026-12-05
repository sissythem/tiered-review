"""Settings read from the environment, one class per area, each with its own prefix."""

from typing import Annotated

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from tiered_review.core.errors import TieredReviewError
from tiered_review.observability import LogFormat


class SettingsError(TieredReviewError):
    """An environment variable is missing or invalid. The message names it, never its value."""


class GitHubSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TIERED_REVIEW_GITHUB_", extra="forbid", frozen=True
    )

    token: SecretStr
    api_url: str = "https://api.github.com"


class ClassifierSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TIERED_REVIEW_CLASSIFIER_", extra="forbid", frozen=True
    )

    api_key: SecretStr
    base_url: str = "https://openrouter.ai/api/v1"
    model: str = "~typesafe/jev-latest"
    timeout: Annotated[float, Field(gt=0, description="Seconds per request")] = 30.0


class LoggingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TIERED_REVIEW_LOG_", extra="forbid", frozen=True)

    format: LogFormat = LogFormat.TEXT


def load_settings[S: BaseSettings](settings: type[S]) -> S:
    """Read `settings` from the environment.

    Raises:
        SettingsError: a variable is missing or invalid; the message names each one.
    """
    try:
        return settings()
    except ValidationError as error:
        prefix = settings.model_config.get("env_prefix", "")
        # The problem's input would be the variable's value, which may be a secret.
        problems = "; ".join(
            f"{prefix}{'_'.join(str(part) for part in problem['loc'])}".upper()
            + f": {problem['msg']}"
            for problem in error.errors()
        )
        raise SettingsError(problems) from error
