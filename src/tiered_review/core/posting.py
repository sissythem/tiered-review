"""Post: turn the triage and review records into what humans see on the pull request.

A review planned from the previous walkthrough's marker is honoured only when that marker is
our own: anyone can paste a marker claiming an approval into a comment of theirs.

The service only orchestrates. The outcome comes from `decide`, the walkthrough from the
renderer, and every write goes through a protocol, so the whole flow runs against fakes.
"""

from typing import Annotated, assert_never

from pydantic import Field

from tiered_review.core.decide import (
    REVIEW_RATE_LIMITED,
    DecisionInput,
    Outcome,
    ReviewRun,
    decide,
)
from tiered_review.core.errors import Dependency, MalformedResponseError
from tiered_review.core.findings import FindingsValidation, validate_findings
from tiered_review.core.gates import evaluate_gates
from tiered_review.core.incremental import PlanKind
from tiered_review.core.injection import scan_for_injection
from tiered_review.core.labels import apply_tier_label
from tiered_review.core.models import (
    CheckConclusion,
    CheckReport,
    Probability,
    PullRequestSnapshot,
    Schema,
    Tier,
)
from tiered_review.core.protocols import (
    ApprovalDismisser,
    AutoMerger,
    AutoMergeResult,
    CheckPublisher,
    CommentPublisher,
    LabelEditor,
    Merger,
    PullRequestReader,
    ReviewPublisher,
)
from tiered_review.core.repo_config import Mode
from tiered_review.core.reviewing import ReviewRecord
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import TriageRecord
from tiered_review.render.marker import MARKER_PREFIX, ReviewState
from tiered_review.render.walkthrough import escape_markdown, render_walkthrough

NOT_ALLOWED_NOTE = "auto-merge is disabled in the repository settings"
UNVERIFIED_APPROVAL = "previous approval could not be verified"
UNVERIFIED_REVIEW = "previous review could not be verified"
DISMISS_MESSAGE = "A new tiered-review run supersedes this approval."

_CHECK_TITLES = {
    CheckConclusion.SUCCESS: "nothing blocks approval",
    CheckConclusion.FAILURE: "blocking findings",
    CheckConclusion.NEUTRAL: "needs a human review",
}

_SCOPE_LABELS = {
    PlanKind.FULL: "Full review",
    PlanKind.INCREMENTAL: "Incremental review",
    PlanKind.CARRY_OVER: "No new review",
}
# Runs after which the marker vouches for the head, so a later run may build on it.
_VOUCHING_RUNS = frozenset({ReviewRun.COMPLETED, ReviewRun.CARRIED_OVER})


class PostRecord(Schema):
    """What the post step did. The CLI turns it into the step summary."""

    stale: Annotated[bool, Field(description="A newer commit arrived, so nothing was written")]
    outcome: Annotated[Outcome | None, Field(description="None when stale or skipped")] = None
    walkthrough: Annotated[str | None, Field(description="Written, or would be in shadow")] = None
    comment_url: Annotated[str | None, Field(description="The walkthrough comment")] = None
    kept_findings: Annotated[int, Field(ge=0)] = 0
    dropped_findings: Annotated[int, Field(ge=0)] = 0
    merge: Annotated[str | None, Field(description="What happened about merging, if tried")] = None


class PostService:
    def __init__(  # noqa: PLR0917 - one capability per protocol, as every service takes them
        self,
        reader: PullRequestReader,
        comments: CommentPublisher,
        checks: CheckPublisher,
        reviews: ReviewPublisher,
        approvals: ApprovalDismisser,
        automerge: AutoMerger,
        merger: Merger,
        labels: LabelEditor,
        *,
        check_name: str,
        app_login: str,
    ) -> None:
        """Publish under `check_name`. Only markers written by `app_login` are trusted."""
        self._reader = reader
        self._comments = comments
        self._checks = checks
        self._reviews = reviews
        self._approvals = approvals
        self._automerge = automerge
        self._merger = merger
        self._labels = labels
        self._check_name = check_name
        self._app_login = app_login.casefold()

    async def post(self, triage: TriageRecord, review: ReviewRecord | None) -> PostRecord:
        """Publish the outcome for the head commit both records describe.

        Raises UpstreamError when GitHub fails or refuses a write.
        """
        pull = triage.snapshot
        snapshot = await self._reader.snapshot(pull.repository, pull.number)
        # A newer commit means a newer run is coming; writing now could overwrite its result.
        if _is_stale(snapshot.head_sha, triage, review):
            return PostRecord(stale=True)
        if triage.triage is None:
            await self._publish_skip(triage)
            return PostRecord(stale=False)
        report = review.report if review is not None else None
        validation = validate_findings(report.findings if report else (), snapshot.files)
        run = self._verified_run(triage, review)
        outcome = decide(self._facts(triage, triage.triage, run, snapshot, validation))
        if run.unverified is not None:
            outcome = outcome.model_copy(update={"reasons": (run.unverified, *outcome.reasons)})
        walkthrough = _walkthrough(
            triage=triage,
            result=triage.triage,
            run=run,
            snapshot=snapshot,
            validation=validation,
            outcome=outcome,
        )
        record = PostRecord(
            stale=False,
            outcome=outcome,
            walkthrough=walkthrough,
            kept_findings=len(validation.kept),
            dropped_findings=len(validation.dropped),
        )
        if not outcome.publish:
            return record
        url, merge = await self._publish(
            snapshot, triage.triage, outcome, walkthrough, validation, mode=triage.config.mode
        )
        return record.model_copy(update={"comment_url": url, "merge": merge})

    def _verified_run(self, triage: TriageRecord, review: ReviewRecord | None) -> _VerifiedRun:
        """The run to decide on, demoted when its plan rests on a marker that is not ours."""
        if review is None:
            return _VerifiedRun(run=ReviewRun.NOT_RUN)
        if review.plan is None or review.plan.kind is PlanKind.FULL:
            return _VerifiedRun(run=review.run, review=review)
        carry_over = review.plan.kind is PlanKind.CARRY_OVER
        previous, author = triage.previous_state, triage.previous_state_author
        ours = author is not None and author.casefold() == self._app_login
        # An incremental review needs a genuine earlier review; a carry-over, an approval.
        if ours and previous is not None and (previous.approved or not carry_over):
            return _VerifiedRun(run=review.run, review=review)
        unverified = UNVERIFIED_APPROVAL if carry_over else UNVERIFIED_REVIEW
        return _VerifiedRun(run=ReviewRun.NOT_RUN, review=review, unverified=unverified)

    async def _publish_skip(self, triage: TriageRecord) -> None:
        # A required check that never reports would block the pull request for good.
        if triage.config.mode is Mode.SHADOW:
            return
        check = CheckReport(
            name=self._check_name,
            conclusion=CheckConclusion.NEUTRAL,
            title=f"skipped: {triage.skipped}",
            summary="tiered-review does not review this pull request.",
        )
        await self._checks.publish_check(
            triage.snapshot.repository, triage.snapshot.head_sha, check
        )

    def _facts(
        self,
        triage: TriageRecord,
        result: TriageResult,
        run: _VerifiedRun,
        snapshot: PullRequestSnapshot,
        validation: FindingsValidation,
    ) -> DecisionInput:
        # Threads change after triage, so the gates are read again from the fresh snapshot.
        blockers = evaluate_gates(snapshot, triage.config.gates, own_check=self._check_name)
        return DecisionInput(
            mode=triage.config.mode,
            tier=result.tier,
            review_run=run.run,
            review_rate_limited=run.rate_limited(),
            findings=validation.kept,
            gate_blockers=blockers,
            injection_probability=self._injection_probability(snapshot, result),
        )

    def _injection_probability(
        self, snapshot: PullRequestSnapshot, result: TriageResult
    ) -> Probability | None:
        # A deterministic hit is certain, whatever the classifier thought. The body is read
        # again, since the author may have edited it after triage.
        if scan_for_injection(snapshot):
            return 1.0
        return result.verdict.reviewer_injection if result.verdict is not None else None

    async def _publish(
        self,
        snapshot: PullRequestSnapshot,
        result: TriageResult,
        outcome: Outcome,
        walkthrough: str,
        validation: FindingsValidation,
        *,
        mode: Mode,
    ) -> tuple[str, str | None]:
        """Return the walkthrough's URL and what happened about merging."""
        repository, number, head_sha = snapshot.repository, snapshot.number, snapshot.head_sha
        # Withdraw first, so an earlier approval or queued merge never outlives this review.
        await self._approvals.dismiss_own_approvals(repository, number, message=DISMISS_MESSAGE)
        # Only automerge mode can have queued a merge, and only its token may touch one: the
        # workflow grants `contents: write` in that mode alone, so elsewhere GitHub refuses.
        if mode.allows(Mode.AUTOMERGE):
            await self._automerge.set_automerge(repository, number, enabled=False)
        url = await self._comments.upsert_comment(
            repository, number, marker=MARKER_PREFIX, body=walkthrough
        )
        await self._label_tier(repository, number, result.tier)
        # Publishing implies a mode past shadow, and every such mode allows inline comments.
        await self._reviews.publish_review(
            repository,
            number,
            head_sha=head_sha,
            body=_review_body(outcome),
            findings=validation.kept,
            approve=outcome.approve,
        )
        await self._checks.publish_check(
            repository, head_sha, _check(self._check_name, result, outcome)
        )
        merge = await self._merge(snapshot) if outcome.enable_automerge else None
        return url, merge

    async def _label_tier(self, repository: str, number: int, tier: Tier) -> None:
        await apply_tier_label(self._labels, repository, number, tier)

    async def _merge(self, snapshot: PullRequestSnapshot) -> str:
        repository, number = snapshot.repository, snapshot.number
        result = await self._automerge.set_automerge(repository, number, enabled=True)
        match result:
            case AutoMergeResult.ENABLED:
                return "auto-merge enabled"
            case AutoMergeResult.ALREADY_MERGEABLE:
                # Our check was the last one outstanding. The pinned head refuses the merge if
                # a commit arrived after the review.
                await self._merger.merge(repository, number, head_sha=snapshot.head_sha)
                return f"merged at {snapshot.head_sha[:7]}"
            case AutoMergeResult.NOT_ALLOWED:
                return NOT_ALLOWED_NOTE
            case AutoMergeResult.DISABLED:
                raise MalformedResponseError(
                    Dependency.GITHUB, "enabling auto-merge answered that it is disabled"
                )
            case _:
                assert_never(result)


def _is_stale(head_sha: str, triage: TriageRecord, review: ReviewRecord | None) -> bool:
    return triage.snapshot.head_sha != head_sha or (
        review is not None and review.head_sha != head_sha
    )


_NOTICE_LIMIT = 300


class _VerifiedRun(Schema):
    run: ReviewRun
    review: ReviewRecord | None = None
    unverified: Annotated[str | None, Field(description="Why the run was demoted")] = None

    def rate_limited(self) -> bool:
        return self.run is ReviewRun.FAILED and self.review is not None and self.review.rate_limited

    def notice(self) -> str | None:
        """Replaces the verdict line when the review did not produce a verdict."""
        if self.rate_limited():
            return REVIEW_RATE_LIMITED
        if self.run is ReviewRun.FAILED and self.review is not None and self.review.error:
            # The error comes from a tool that read the pull request: escape and cap it.
            return f"review failed: {escape_markdown(self.review.error[:_NOTICE_LIMIT])}"
        if self.run is ReviewRun.SKIPPED_SECRETS:
            return "review skipped: the new commits contain what look like secrets"
        return None

    def scope(self) -> str | None:
        """What this run covered and why, for humans."""
        plan = self.review.plan if self.review is not None else None
        if plan is None:
            return None
        scope = f"{_SCOPE_LABELS[plan.kind]}: {plan.reason}"
        return scope if self.unverified is None else f"{scope}; {self.unverified}"


def _walkthrough(
    *,
    triage: TriageRecord,
    result: TriageResult,
    run: _VerifiedRun,
    snapshot: PullRequestSnapshot,
    validation: FindingsValidation,
    outcome: Outcome,
) -> str:
    report = run.review.report if run.review is not None else None
    state = ReviewState(
        head_sha=snapshot.head_sha,
        base_sha=snapshot.base_sha,
        tier=result.tier,
        reviewed=run.run in _VOUCHING_RUNS,
        patch_id=run.review.patch_id if run.review is not None else None,
        approved=outcome.approve,
    )
    # The walkthrough counts what was posted, not what the reviewer proposed.
    kept = report.model_copy(update={"findings": validation.kept}) if report else None
    return render_walkthrough(
        triage=result,
        report=kept,
        files=snapshot.files,
        repository=snapshot.repository,
        mode_label=str(triage.config.mode),
        state=state,
        scope=run.scope(),
        carried_over=run.run is ReviewRun.CARRIED_OVER,
        notice=run.notice(),
    )


def _review_body(outcome: Outcome) -> str:
    if outcome.approve:
        return "tiered-review found nothing blocking. See the walkthrough for details."
    return "tiered-review left comments on the lines below. See the walkthrough for the outcome."


def _check(name: str, result: TriageResult, outcome: Outcome) -> CheckReport:
    reasons = outcome.reasons or ("nothing blocks approval",)
    return CheckReport(
        name=name,
        conclusion=outcome.conclusion,
        title=f"{result.tier}: {_CHECK_TITLES[outcome.conclusion]}",
        summary="\n".join(f"- {reason}" for reason in reasons),
    )
