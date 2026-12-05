import pytest

from tests.builders import changed_file, snapshot, verdict
from tiered_review.core.gates import GateBlocker, GateKind
from tiered_review.core.models import ClassifierVerdict, PullRequestSnapshot, Tier
from tiered_review.core.policy import Disqualifier
from tiered_review.core.tier import FORCE_COMPLEX_LABEL, TierSettings, TriageResult, decide_tier

SETTINGS = TierSettings(threshold=0.8, max_changed_lines=200)
CONFIDENT = verdict(light=0.9, low=0.9, safe_lane=0.9)
DRAFT = GateBlocker(kind=GateKind.DRAFT, detail="pull request is a draft")
CI_CONFIG = Disqualifier(path=".github/workflows/ci.yml", reason="CI and automation config")
FORCED = frozenset({FORCE_COMPLEX_LABEL})


def decide(
    pull_request: PullRequestSnapshot | None = None,
    *,
    triage_verdict: ClassifierVerdict | None = CONFIDENT,
    disqualifiers: tuple[Disqualifier, ...] = (),
    gate_blockers: tuple[GateBlocker, ...] = (),
) -> TriageResult:
    return decide_tier(
        pull_request or snapshot(),
        verdict=triage_verdict,
        disqualifiers=disqualifiers,
        gate_blockers=gate_blockers,
        settings=SETTINGS,
    )


def test_a_confident_small_clean_pull_request_is_simple():
    result = decide()

    assert result.tier is Tier.SIMPLE
    assert result.reasons == ()
    assert result.verdict == CONFIDENT


@pytest.mark.parametrize(
    ("triage_verdict", "reasons"),
    [
        (verdict(light=0.8, low=0.8, safe_lane=0.8), ()),
        (verdict(light=0.79), ("review effort light only 0.79 (needs 0.80)",)),
        (verdict(low=0.62), ("risk low only 0.62 (needs 0.80)",)),
        (verdict(safe_lane=0.5), ("safe lane only 0.50 (needs 0.80)",)),
    ],
)
def test_each_probability_must_reach_the_threshold(
    triage_verdict: ClassifierVerdict, reasons: tuple[str, ...]
):
    assert decide(triage_verdict=triage_verdict).reasons == reasons


def test_a_missing_verdict_is_complex_and_degraded():
    result = decide(triage_verdict=None)

    assert result.tier is Tier.COMPLEX
    assert result.reasons == ("classifier unavailable",)
    assert result.verdict is None


@pytest.mark.parametrize(
    ("pull_request", "disqualifiers", "gate_blockers", "reason"),
    [
        (
            snapshot(),
            (CI_CONFIG,),
            (),
            ".github/workflows/ci.yml touches CI and automation config",
        ),
        (snapshot(), (), (DRAFT,), "pull request is a draft"),
        (
            snapshot(changed_file(additions=150, deletions=51)),
            (),
            (),
            "201 changed lines (limit 200)",
        ),
        (snapshot(labels=FORCED), (), (), f"labelled {FORCE_COMPLEX_LABEL}"),
    ],
)
def test_each_code_check_alone_makes_it_complex(
    pull_request: PullRequestSnapshot,
    disqualifiers: tuple[Disqualifier, ...],
    gate_blockers: tuple[GateBlocker, ...],
    reason: str,
):
    result = decide(pull_request, disqualifiers=disqualifiers, gate_blockers=gate_blockers)

    assert result.tier is Tier.COMPLEX
    assert result.reasons == (reason,)
    assert result.disqualifiers == disqualifiers
    assert result.gate_blockers == gate_blockers


def test_every_reason_is_listed_not_only_the_first():
    result = decide(
        snapshot(changed_file(additions=300), labels=FORCED),
        triage_verdict=verdict(low=0.62, safe_lane=0.1),
        disqualifiers=(CI_CONFIG,),
        gate_blockers=(DRAFT,),
    )

    assert result.reasons == (
        "risk low only 0.62 (needs 0.80)",
        "safe lane only 0.10 (needs 0.80)",
        ".github/workflows/ci.yml touches CI and automation config",
        "pull request is a draft",
        "301 changed lines (limit 200)",
        f"labelled {FORCE_COMPLEX_LABEL}",
    )


def test_a_degraded_verdict_still_lists_the_other_reasons():
    result = decide(triage_verdict=None, gate_blockers=(DRAFT,))

    assert result.reasons == ("classifier unavailable", "pull request is a draft")


@pytest.mark.parametrize(("additions", "tier"), [(199, Tier.SIMPLE), (200, Tier.COMPLEX)])
def test_the_size_cap_is_inclusive(additions: int, tier: Tier):
    # changed_file adds one deletion, so 199 additions is exactly the cap.
    assert decide(snapshot(changed_file(additions=additions))).tier is tier


def test_lockfiles_do_not_count_towards_the_size_cap():
    pull_request = snapshot(
        changed_file("src/app.py", additions=10, deletions=0),
        changed_file("uv.lock", additions=900, deletions=400),
        changed_file("web/package-lock.json", additions=2000, deletions=0),
    )

    result = decide(pull_request)

    assert result.changed_lines == 10
    assert result.tier is Tier.SIMPLE


def test_other_labels_do_not_force_complex():
    assert decide(snapshot(labels=frozenset({"tiered-review:simple"}))).tier is Tier.SIMPLE


def test_a_shortfall_never_displays_as_meeting_the_threshold():
    result = decide_tier(
        snapshot(),
        verdict=verdict(low=0.7999),
        disqualifiers=(),
        gate_blockers=(),
        settings=TierSettings(),
    )

    assert "risk low only 0.79 (needs 0.80)" in result.reasons
