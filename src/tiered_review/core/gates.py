"""Conditions that keep a pull request off the simple path, whatever the classifier says."""

from enum import StrEnum
from typing import assert_never

from tiered_review.core.models import (
    CheckConclusion,
    CheckRun,
    PullRequestSnapshot,
    ReviewThread,
    Schema,
)


class ThreadGate(StrEnum):
    HUMAN = "human"
    ALL = "all"
    NONE = "none"


class GateSettings(Schema):
    draft: bool = True
    unresolved_threads: ThreadGate = ThreadGate.HUMAN
    failed_checks: bool = True


class GateKind(StrEnum):
    DRAFT = "draft"
    UNRESOLVED_THREADS = "unresolved_threads"
    FAILED_CHECKS = "failed_checks"


class GateBlocker(Schema):
    kind: GateKind
    detail: str


# Pending, neutral and skipped checks say nothing bad about the change, so they never block.
_FAILED = frozenset(
    {
        CheckConclusion.FAILURE,
        CheckConclusion.CANCELLED,
        CheckConclusion.TIMED_OUT,
        CheckConclusion.ACTION_REQUIRED,
    }
)


def evaluate_gates(
    snapshot: PullRequestSnapshot, settings: GateSettings, *, own_check: str
) -> tuple[GateBlocker, ...]:
    """Every enabled gate the pull request trips, in a stable order.

    `own_check` is this tool's own check run, left out so the tool never blocks itself.
    """
    blockers = (
        _draft_blocker(snapshot) if settings.draft else None,
        _thread_blocker(snapshot.threads, settings.unresolved_threads),
        _check_blocker(snapshot.checks, own_check) if settings.failed_checks else None,
    )
    return tuple(blocker for blocker in blockers if blocker is not None)


def _draft_blocker(snapshot: PullRequestSnapshot) -> GateBlocker | None:
    if not snapshot.draft:
        return None
    return GateBlocker(kind=GateKind.DRAFT, detail="pull request is a draft")


def _counts(thread: ReviewThread, gate: ThreadGate) -> bool:
    match gate:
        case ThreadGate.HUMAN:
            return not thread.resolved and not thread.author_is_bot
        case ThreadGate.ALL:
            return not thread.resolved
        case ThreadGate.NONE:
            return False
        case _:
            assert_never(gate)


def _thread_blocker(threads: tuple[ReviewThread, ...], gate: ThreadGate) -> GateBlocker | None:
    count = sum(1 for thread in threads if _counts(thread, gate))
    if count == 0:
        return None
    noun = "thread" if count == 1 else "threads"
    return GateBlocker(kind=GateKind.UNRESOLVED_THREADS, detail=f"{count} unresolved {noun}")


def _check_blocker(checks: tuple[CheckRun, ...], own_check: str) -> GateBlocker | None:
    failed = [
        check.name for check in checks if check.conclusion in _FAILED and check.name != own_check
    ]
    if not failed:
        return None
    return GateBlocker(kind=GateKind.FAILED_CHECKS, detail=f"failed: {', '.join(failed)}")
