import pytest
from pydantic import ValidationError

from tests.builders import decision_input, finding
from tiered_review.core.decide import (
    REVIEW_RATE_LIMITED,
    DecisionInput,
    Outcome,
    ReviewRun,
    decide,
)
from tiered_review.core.gates import GateBlocker, GateKind
from tiered_review.core.models import CheckConclusion, Severity, Tier
from tiered_review.core.repo_config import Mode

SUCCESS = CheckConclusion.SUCCESS
FAILURE = CheckConclusion.FAILURE
NEUTRAL = CheckConclusion.NEUTRAL

BLOCKING = (finding(severity=Severity.BLOCKING), finding(severity=Severity.NIT))
THREADS = (GateBlocker(kind=GateKind.UNRESOLVED_THREADS, detail="2 unresolved threads"),)
INJECTION = "possible prompt injection (0.70, threshold 0.50)"
NEVER_AUTOMERGED = "complex pull requests are never auto-merged"


@pytest.mark.parametrize(
    ("facts", "conclusion", "approve", "automerge", "reasons"),
    [
        pytest.param(decision_input(), SUCCESS, True, True, (), id="everything fine auto-merges"),
        pytest.param(
            decision_input(mode=Mode.APPROVE),
            SUCCESS,
            True,
            False,
            (),
            id="simple in approve mode approves without auto-merge",
        ),
        pytest.param(
            decision_input(tier=Tier.COMPLEX),
            SUCCESS,
            True,
            False,
            (NEVER_AUTOMERGED,),
            id="complex in automerge mode is approved but never auto-merged",
        ),
        pytest.param(
            decision_input(findings=BLOCKING),
            FAILURE,
            False,
            False,
            ("1 blocking finding",),
            id="blocking finding with everything else fine",
        ),
        pytest.param(
            decision_input(findings=BLOCKING, review_run=ReviewRun.FAILED),
            FAILURE,
            False,
            False,
            ("1 blocking finding", "review failed"),
            id="blocking finding outranks a failed review",
        ),
        pytest.param(
            decision_input(findings=(finding(severity=Severity.SUGGESTION),)),
            SUCCESS,
            True,
            True,
            (),
            id="non-blocking findings do not stop approval",
        ),
        pytest.param(
            decision_input(review_run=ReviewRun.CARRIED_OVER),
            SUCCESS,
            True,
            True,
            (),
            id="carried-over approval counts as a clean review",
        ),
        pytest.param(
            decision_input(review_run=ReviewRun.FAILED),
            NEUTRAL,
            False,
            False,
            ("review failed",),
            id="failed review",
        ),
        pytest.param(
            decision_input(review_run=ReviewRun.FAILED).model_copy(
                update={"review_rate_limited": True}
            ),
            NEUTRAL,
            False,
            False,
            (REVIEW_RATE_LIMITED,),
            id="rate-limited review names the remedy",
        ),
        pytest.param(
            decision_input(review_run=ReviewRun.SKIPPED_SECRETS),
            NEUTRAL,
            False,
            False,
            ("review skipped: possible secrets in the diff",),
            id="review skipped for secrets",
        ),
        pytest.param(
            decision_input(review_run=ReviewRun.NOT_RUN),
            NEUTRAL,
            False,
            False,
            ("review did not run",),
            id="review not run",
        ),
        pytest.param(
            decision_input(injection_probability=0.7),
            NEUTRAL,
            False,
            False,
            (INJECTION,),
            id="injection above the threshold",
        ),
        pytest.param(
            decision_input(injection_probability=0.5),
            NEUTRAL,
            False,
            False,
            ("possible prompt injection (0.50, threshold 0.50)",),
            id="injection at the threshold",
        ),
        pytest.param(
            decision_input(injection_probability=None),
            NEUTRAL,
            False,
            False,
            ("prompt-injection check unavailable",),
            id="unknown injection probability",
        ),
        pytest.param(
            decision_input(gate_blockers=THREADS),
            NEUTRAL,
            False,
            False,
            ("2 unresolved threads",),
            id="unresolved human threads",
        ),
        pytest.param(
            decision_input(mode=Mode.COMMENT),
            NEUTRAL,
            False,
            False,
            ("mode comment does not approve",),
            id="comment mode",
        ),
        pytest.param(
            decision_input(
                review_run=ReviewRun.NOT_RUN,
                injection_probability=0.7,
                gate_blockers=THREADS,
                mode=Mode.COMMENT,
            ),
            NEUTRAL,
            False,
            False,
            (
                "review did not run",
                INJECTION,
                "2 unresolved threads",
                "mode comment does not approve",
            ),
            id="every neutral cause is listed",
        ),
    ],
)
def test_the_outcome_follows_the_precedence_of_the_rules(
    facts: DecisionInput,
    conclusion: CheckConclusion,
    approve: bool,
    automerge: bool,
    reasons: tuple[str, ...],
):
    outcome = decide(facts)

    assert (outcome.conclusion, outcome.approve, outcome.enable_automerge) == (
        conclusion,
        approve,
        automerge,
    )
    assert outcome.reasons == reasons
    assert outcome.publish


def test_only_unresolved_threads_among_the_gates_stop_approval():
    draft = GateBlocker(kind=GateKind.DRAFT, detail="pull request is a draft")
    failed = GateBlocker(kind=GateKind.FAILED_CHECKS, detail="failed: lint")

    assert decide(decision_input(gate_blockers=(draft, failed))).approve


@pytest.mark.parametrize("tier", list(Tier))
def test_shadow_decides_as_automerge_without_publishing(tier: Tier):
    shadow = decide(decision_input(mode=Mode.SHADOW, tier=tier))
    automerge = decide(decision_input(mode=Mode.AUTOMERGE, tier=tier))

    assert not shadow.publish
    assert shadow == automerge.model_copy(update={"publish": False})


@pytest.mark.parametrize(
    ("conclusion", "approve", "automerge"),
    [
        (CheckConclusion.PENDING, False, False),
        (CheckConclusion.SKIPPED, False, False),
        (CheckConclusion.NEUTRAL, True, False),
        (CheckConclusion.SUCCESS, False, True),
    ],
)
def test_an_inconsistent_outcome_is_rejected(
    conclusion: CheckConclusion, approve: bool, automerge: bool
):
    with pytest.raises(ValidationError):
        Outcome(
            conclusion=conclusion,
            approve=approve,
            enable_automerge=automerge,
            publish=True,
            reasons=(),
        )
