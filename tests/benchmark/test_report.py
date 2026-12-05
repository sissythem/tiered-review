import pytest

from tests.benchmark.rows import (
    CI_FILE,
    FAILED_CHECK,
    UNSURE,
    big_file,
    failed,
    skipped,
    triaged,
)
from tiered_review.benchmark.render import render_markdown
from tiered_review.benchmark.report import (
    ConfusionMatrix,
    DecidingFactor,
    PullRef,
    build_report,
    deciding_factor,
    exceeds_false_simple,
)
from tiered_review.benchmark.runner import BenchmarkRow
from tiered_review.core.models import Tier
from tiered_review.core.tier import FORCE_COMPLEX_LABEL

S, C = Tier.SIMPLE, Tier.COMPLEX


@pytest.mark.parametrize(
    ("row", "factor"),
    [
        (triaged(S), DecidingFactor.CLASSIFIER),
        (triaged(S, answer=UNSURE), DecidingFactor.CLASSIFIER),
        (
            triaged(C, disqualifiers=(CI_FILE,), gate_blockers=(FAILED_CHECK,)),
            DecidingFactor.POLICY,
        ),
        (triaged(C, gate_blockers=(FAILED_CHECK,), files=(big_file(),)), DecidingFactor.GATES),
        (triaged(C, files=(big_file(),)), DecidingFactor.SIZE),
        (triaged(C, labels=frozenset({FORCE_COMPLEX_LABEL})), DecidingFactor.LABEL),
        (triaged(C, answer=None), DecidingFactor.CLASSIFIER_UNAVAILABLE),
        (triaged(C, answer=None, disqualifiers=(CI_FILE,)), DecidingFactor.POLICY),
    ],
    ids=[
        "confident",
        "unsure",
        "policy-first",
        "gates-before-size",
        "size",
        "label",
        "unavailable",
        "rule-beats-unavailable",
    ],
)
def test_names_what_settled_the_tier(row: BenchmarkRow, factor: DecidingFactor):
    assert row.record is not None
    assert deciding_factor(row.record) is factor


def test_a_skipped_record_has_no_deciding_factor():
    record = skipped(S).record
    assert record is not None

    with pytest.raises(ValueError, match="skipped"):
        deciding_factor(record)


@pytest.mark.parametrize(
    ("rows", "confusion", "false_simple_rate", "false_complex_rate"),
    [
        ((), ConfusionMatrix(), None, None),
        (
            (triaged(S), triaged(C, answer=UNSURE)),
            ConfusionMatrix(true_simple=1, true_complex=1),
            0.0,
            0.0,
        ),
        (
            (triaged(S), triaged(S), triaged(S), triaged(C)),
            ConfusionMatrix(true_simple=3, false_simple=1),
            0.25,
            None,
        ),
        (
            (triaged(S, answer=UNSURE), triaged(C, answer=UNSURE)),
            ConfusionMatrix(false_complex=1, true_complex=1),
            None,
            0.5,
        ),
        ((skipped(C), failed(S), triaged(C)), ConfusionMatrix(false_simple=1), 1.0, None),
    ],
    ids=["empty", "all-right", "one-false-simple", "wasted-spend", "skips-and-errors-left-out"],
)
def test_scores_triage_against_the_labels(
    rows: tuple[BenchmarkRow, ...],
    confusion: ConfusionMatrix,
    false_simple_rate: float | None,
    false_complex_rate: float | None,
):
    report = build_report(rows)

    assert report.confusion == confusion
    assert report.false_simple_rate == false_simple_rate
    assert report.false_complex_rate == false_complex_rate


def test_counts_every_row_and_names_each_false_simple():
    rows = (
        triaged(C, number=4, note="touches auth"),
        triaged(C, answer=None),
        triaged(S, disqualifiers=(CI_FILE,)),
        skipped(C),
        failed(S),
    )

    report = build_report(rows, cost_per_call_usd=0.5)

    counts = (report.entries, report.triaged, report.skipped, report.errors)
    assert counts == (5, 3, 1, 1)
    assert report.false_simples == (
        PullRef(repository="octo/widgets", number=4, note="touches auth"),
    )
    assert report.classifier_unavailable == 1
    assert report.estimated_cost_usd == 1.0
    assert report.deciding_factors == {
        DecidingFactor.POLICY: 1,
        DecidingFactor.GATES: 0,
        DecidingFactor.SIZE: 0,
        DecidingFactor.LABEL: 0,
        DecidingFactor.CLASSIFIER_UNAVAILABLE: 1,
        DecidingFactor.CLASSIFIER: 1,
    }


def test_leaves_the_cost_out_without_a_price():
    assert build_report((triaged(S),)).estimated_cost_usd is None


@pytest.mark.parametrize(
    ("rows", "limit", "exceeds"),
    [
        ((triaged(S), triaged(C)), 0.4, True),
        ((triaged(S), triaged(C)), 0.5, False),
        ((triaged(C, answer=UNSURE),), 0.0, False),
    ],
    ids=["above", "at-the-limit", "no-simple-calls"],
)
def test_gates_on_the_false_simple_rate(
    rows: tuple[BenchmarkRow, ...], limit: float, exceeds: bool
):
    assert exceeds_false_simple(build_report(rows), limit) is exceeds


def test_renders_the_matrix_the_rates_and_the_false_simples():
    report = build_report(
        (triaged(S), triaged(C, number=9, note="migration")), cost_per_call_usd=0.01
    )

    text = render_markdown(report)

    assert "| simple | 1 | 1 |" in text
    assert "**False-simple rate: 50.0%**" in text
    assert "0.0200 USD" in text
    assert "- octo/widgets#9: migration" in text


def test_renders_missing_rates_and_cost_plainly():
    text = render_markdown(build_report(()))

    assert "False-simple rate: n/a" in text
    assert "not estimated" in text
    assert "Called simple, labelled complex" not in text
