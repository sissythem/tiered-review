"""Triage: read a pull request and its configuration, then decide its tier.

The service only orchestrates. Every decision lives in the pure functions it calls, and every
dependency arrives through a protocol, so the whole flow runs against in-memory fakes.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from tiered_review.core.errors import MalformedResponseError, RateLimitedError, UpstreamError
from tiered_review.core.gates import evaluate_gates
from tiered_review.core.models import (
    ClassifierVerdict,
    PullRequestSnapshot,
    Schema,
)
from tiered_review.core.policy import Policy
from tiered_review.core.protocols import (
    Classifier,
    CommentReader,
    PullRequestReader,
    RepositoryFileReader,
)
from tiered_review.core.repo_config import CONFIG_PATH, RepoConfig, parse_repo_config
from tiered_review.core.state import StateSettings, build_state
from tiered_review.core.tier import ClassifierOutage, TriageResult, decide_tier
from tiered_review.render.marker import MARKER_PREFIX, ReviewState, find_state

SKIP_LABEL = "tiered-review:skip"


class SkipReason(StrEnum):
    # Dependency bots have their own approval path, so a second opinion only adds noise.
    BOT_AUTHOR = "bot_author"
    DRAFT = "draft"
    SKIP_LABEL = "skip_label"


class TriageRecord(Schema):
    """What triage decided about one pull request at one head commit. It is the job's artefact."""

    snapshot: Annotated[
        PullRequestSnapshot, Field(description="The pull request as triage read it")
    ]
    config: RepoConfig
    skipped: SkipReason | None = None
    triage: Annotated[TriageResult | None, Field(description="None when skipped")] = None
    classifier_error: Annotated[
        str | None, Field(description="Why the classifier gave no verdict, when it failed")
    ] = None
    # Recorded, never trusted: anyone can paste a marker, so the post step checks the author.
    previous_state: Annotated[
        ReviewState | None, Field(description="The newest walkthrough marker, by anyone")
    ] = None
    previous_state_author: Annotated[
        str | None, Field(description="Who wrote that marker's comment")
    ] = None

    @model_validator(mode="after")
    def _skipped_or_triaged(self) -> Self:
        if (self.skipped is None) == (self.triage is None):
            raise ValueError("a record is either skipped or triaged, never both or neither")
        return self


def skip_reason(snapshot: PullRequestSnapshot) -> SkipReason | None:
    """Why the pull request needs no triage at all, or None when it does."""
    if snapshot.author_is_bot:
        return SkipReason.BOT_AUTHOR
    if snapshot.draft:
        return SkipReason.DRAFT
    if SKIP_LABEL in snapshot.labels:
        return SkipReason.SKIP_LABEL
    return None


class TriageService:
    def __init__(
        self,
        reader: PullRequestReader,
        files: RepositoryFileReader,
        classifier: Classifier,
        comments: CommentReader,
        *,
        own_check: str,
    ) -> None:
        self._reader = reader
        self._files = files
        self._classifier = classifier
        self._comments = comments
        self._own_check = own_check

    async def triage(self, repository: str, number: int) -> TriageRecord:
        """Raises UpstreamError when GitHub fails, and InvalidConfigError for a broken config."""
        snapshot = await self._reader.snapshot(repository, number)
        config = await self._config(snapshot)
        skipped = skip_reason(snapshot)
        if skipped is not None:
            return TriageRecord(snapshot=snapshot, config=config, skipped=skipped)
        verdict, classifier_error = await self._classify(snapshot, config)
        result = self._decide(snapshot, config, verdict, _outage(classifier_error))
        previous, author = await self._previous_state(snapshot)
        return TriageRecord(
            snapshot=snapshot,
            config=config,
            triage=result,
            classifier_error=None if classifier_error is None else str(classifier_error),
            previous_state=previous,
            previous_state_author=author,
        )

    async def _previous_state(
        self, snapshot: PullRequestSnapshot
    ) -> tuple[ReviewState | None, str | None]:
        comment = await self._comments.last_marked_comment(
            snapshot.repository, snapshot.number, marker=MARKER_PREFIX
        )
        if comment is None:
            return None, None
        try:
            return find_state(comment.body), comment.author
        except MalformedResponseError:
            # Anyone can post a broken marker, and it must not stop the review. With no
            # previous state the review is planned in full, the careful path.
            return None, None

    async def _config(self, snapshot: PullRequestSnapshot) -> RepoConfig:
        # The base commit, never the head, so a pull request cannot loosen its own review.
        text = await self._files.read_file(snapshot.repository, CONFIG_PATH, snapshot.base_sha)
        return parse_repo_config(text)

    async def _classify(
        self, snapshot: PullRequestSnapshot, config: RepoConfig
    ) -> tuple[ClassifierVerdict | None, UpstreamError | None]:
        state = build_state(snapshot, repository_context=config.context, settings=StateSettings())
        try:
            return await self._classifier.classify(state), None
        except UpstreamError as error:
            # A classifier outage must not fail the job. With no verdict, decide_tier sends the
            # pull request down the careful path, and the record keeps the reason.
            return None, error

    def _decide(
        self,
        snapshot: PullRequestSnapshot,
        config: RepoConfig,
        verdict: ClassifierVerdict | None,
        outage: ClassifierOutage,
    ) -> TriageResult:
        policy = Policy.with_repository_rules(config.policy.rules)
        return decide_tier(
            snapshot,
            verdict=verdict,
            disqualifiers=policy.disqualifiers(snapshot.files),
            gate_blockers=evaluate_gates(snapshot, config.gates, own_check=self._own_check),
            settings=config.tier,
            outage=outage,
        )


def _outage(error: UpstreamError | None) -> ClassifierOutage:
    if isinstance(error, RateLimitedError):
        return ClassifierOutage.RATE_LIMITED
    return ClassifierOutage.UNAVAILABLE
