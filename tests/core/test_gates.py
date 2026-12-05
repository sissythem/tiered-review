import pytest

from tests.builders import check, snapshot_with, thread
from tiered_review.core.gates import (
    GateBlocker,
    GateKind,
    GateSettings,
    ThreadGate,
    evaluate_gates,
)
from tiered_review.core.models import CheckConclusion, PullRequestSnapshot

OWN_CHECK = "tiered-review/gate"
DEFAULTS = GateSettings()


def gates(
    snapshot: PullRequestSnapshot, settings: GateSettings = DEFAULTS
) -> tuple[GateBlocker, ...]:
    return evaluate_gates(snapshot, settings, own_check=OWN_CHECK)


def test_a_ready_pull_request_with_green_checks_and_no_threads_is_not_blocked():
    pull_request = snapshot_with(threads=(thread(resolved=True),), checks=(check(),))

    assert gates(pull_request) == ()


def test_a_draft_blocks():
    assert gates(snapshot_with(draft=True)) == (
        GateBlocker(kind=GateKind.DRAFT, detail="pull request is a draft"),
    )


def test_a_draft_does_not_block_when_the_draft_gate_is_off():
    assert gates(snapshot_with(draft=True), GateSettings(draft=False)) == ()


BOT_AND_HUMAN = (thread(bot=True), thread(bot=True), thread(), thread(resolved=True))


@pytest.mark.parametrize(
    ("gate", "expected"),
    [
        (ThreadGate.HUMAN, ("1 unresolved thread",)),
        (ThreadGate.ALL, ("3 unresolved threads",)),
        (ThreadGate.NONE, ()),
    ],
)
def test_unresolved_threads_are_counted_according_to_the_gate(
    gate: ThreadGate, expected: tuple[str, ...]
):
    blockers = gates(snapshot_with(threads=BOT_AND_HUMAN), GateSettings(unresolved_threads=gate))

    assert tuple(b.detail for b in blockers) == expected
    assert all(b.kind is GateKind.UNRESOLVED_THREADS for b in blockers)


def test_only_bot_threads_do_not_block_under_the_human_gate():
    assert gates(snapshot_with(threads=(thread(bot=True),))) == ()


@pytest.mark.parametrize(
    "conclusion",
    [
        CheckConclusion.FAILURE,
        CheckConclusion.CANCELLED,
        CheckConclusion.TIMED_OUT,
        CheckConclusion.ACTION_REQUIRED,
    ],
)
def test_a_failed_check_blocks(conclusion: CheckConclusion):
    assert gates(snapshot_with(checks=(check("lint", conclusion),))) == (
        GateBlocker(kind=GateKind.FAILED_CHECKS, detail="failed: lint"),
    )


@pytest.mark.parametrize(
    "conclusion",
    [
        CheckConclusion.PENDING,
        CheckConclusion.SUCCESS,
        CheckConclusion.NEUTRAL,
        CheckConclusion.SKIPPED,
    ],
)
def test_a_pending_or_passing_check_does_not_block(conclusion: CheckConclusion):
    assert gates(snapshot_with(checks=(check("lint", conclusion),))) == ()


def test_every_failed_check_is_named_in_order():
    checks = (
        check("lint", CheckConclusion.FAILURE),
        check("build"),
        check("tests", CheckConclusion.TIMED_OUT),
    )

    assert gates(snapshot_with(checks=checks))[0].detail == "failed: lint, tests"


def test_the_tool_never_blocks_on_its_own_check():
    assert gates(snapshot_with(checks=(check(OWN_CHECK, CheckConclusion.FAILURE),))) == ()


def test_failed_checks_do_not_block_when_the_gate_is_off():
    pull_request = snapshot_with(checks=(check("lint", CheckConclusion.FAILURE),))

    assert gates(pull_request, GateSettings(failed_checks=False)) == ()


def test_every_tripped_gate_is_reported():
    pull_request = snapshot_with(
        draft=True, threads=(thread(),), checks=(check("lint", CheckConclusion.FAILURE),)
    )

    assert [b.kind for b in gates(pull_request)] == [
        GateKind.DRAFT,
        GateKind.UNRESOLVED_THREADS,
        GateKind.FAILED_CHECKS,
    ]
