"""The per-repository configuration, `.github/tiered-review.yml`.

The file is always read from the pull request's base branch, never from its head, so a pull
request cannot loosen its own review. Every field has a default, and the defaults are the most
careful setting, so a repository without the file gets triage in shadow mode only.
"""

from enum import StrEnum
from typing import Annotated, Literal

import yaml
from pydantic import Field, ValidationError

from tiered_review.core.errors import InvalidConfigError
from tiered_review.core.gates import GateSettings
from tiered_review.core.models import Schema
from tiered_review.core.policy import PolicyRule
from tiered_review.core.tier import TierSettings

CONFIG_PATH = ".github/tiered-review.yml"


class Mode(StrEnum):
    """How far the tool may act. Each mode includes everything the modes before it allow."""

    SHADOW = "shadow"
    COMMENT = "comment"
    APPROVE = "approve"
    AUTOMERGE = "automerge"

    def allows(self, other: Mode) -> bool:
        """Whether this mode permits what `other` does."""
        order = tuple(Mode)
        return order.index(self) >= order.index(other)


class ReviewModels(Schema):
    simple: Annotated[str, Field(min_length=1, description="Claude model for simple reviews")] = (
        "claude-sonnet-5-5"
    )
    complex: Annotated[str, Field(min_length=1, description="Claude model for complex reviews")] = (
        "claude-opus-5-5"
    )
    verifier: Annotated[
        str, Field(min_length=1, description="Claude model that checks findings")
    ] = "claude-haiku-5-5"


class PolicyConfig(Schema):
    rules: Annotated[
        tuple[PolicyRule, ...],
        Field(description="Rules added to the defaults; the defaults cannot be removed"),
    ] = ()


class RepoConfig(Schema):
    version: Annotated[Literal[1], Field(description="Schema version of this file")] = 1
    mode: Annotated[
        Mode,
        Field(
            description="shadow: job summary only; comment: post the review; "
            "approve: may approve; automerge: may enable auto-merge on simple pull requests"
        ),
    ] = Mode.SHADOW
    context: Annotated[
        str,
        Field(max_length=4000, description="Background on the repository given to reviewers"),
    ] = ""
    policy: Annotated[PolicyConfig, Field(description="Paths that rule out the simple tier")] = (
        PolicyConfig()
    )
    gates: Annotated[
        GateSettings, Field(description="Conditions that keep a pull request off the simple tier")
    ] = GateSettings()
    tier: Annotated[
        TierSettings, Field(description="Classifier threshold and size cap for the simple tier")
    ] = TierSettings()
    models: Annotated[
        ReviewModels, Field(description="Claude models used for each kind of review")
    ] = ReviewModels()


def parse_repo_config(text: str | None, *, source: str = CONFIG_PATH) -> RepoConfig:
    """The configuration in `text`, or the defaults when there is no file or it is empty.

    Raises:
        InvalidConfigError: the text is not YAML, not a mapping, or does not fit the schema.
    """
    if text is None:
        return RepoConfig()
    try:
        data: object = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise InvalidConfigError(f"{source}: not valid YAML: {error}") from error
    if data is None:
        return RepoConfig()
    if not isinstance(data, dict):
        raise InvalidConfigError(f"{source}: expected a mapping, got {type(data).__name__}")
    try:
        return RepoConfig.model_validate(data)
    except ValidationError as error:
        raise InvalidConfigError(f"{source}: {_problems(error)}") from error


def _problems(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in problem['loc']) or '(root)'}: {problem['msg']}"
        for problem in error.errors()
    )
