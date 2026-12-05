"""The report as markdown, for a terminal or a job summary."""

from tiered_review.benchmark.report import BenchmarkReport


def render_markdown(report: BenchmarkReport) -> str:
    matrix = report.confusion
    lines = [
        "## Triage benchmark",
        "",
        f"{report.entries} labelled, {report.triaged} triaged, {report.skipped} skipped, "
        f"{report.errors} errors, classifier unavailable {report.classifier_unavailable}",
        "",
        "| predicted \\ label | simple | complex |",
        "| --- | --- | --- |",
        f"| simple | {matrix.true_simple} | {matrix.false_simple} |",
        f"| complex | {matrix.false_complex} | {matrix.true_complex} |",
        "",
        f"- **False-simple rate: {_percent(report.false_simple_rate)}**",
        f"- False-complex rate (wasted spend): {_percent(report.false_complex_rate)}",
        f"- Estimated triage cost: {_cost(report.estimated_cost_usd)}",
        "",
        "### Deciding factor",
        "",
        *(f"- {factor}: {count}" for factor, count in report.deciding_factors.items()),
    ]
    if report.false_simples:
        lines += ["", "### Called simple, labelled complex", ""]
        lines += (
            f"- {pull.repository}#{pull.number}" + (f": {pull.note}" if pull.note else "")
            for pull in report.false_simples
        )
    return "\n".join(lines) + "\n"


def _percent(rate: float | None) -> str:
    return "n/a (no pull requests in that tier)" if rate is None else f"{rate:.1%}"


def _cost(cost: float | None) -> str:
    return "not estimated (pass --cost-per-call)" if cost is None else f"{cost:.4f} USD"
