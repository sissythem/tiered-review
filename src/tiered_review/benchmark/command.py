"""The `tiered-review benchmark` command. cli.py only registers it."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from tiered_review.benchmark.dataset import BenchmarkEntry, parse_dataset
from tiered_review.benchmark.render import render_markdown
from tiered_review.benchmark.report import BenchmarkReport, build_report, exceeds_false_simple
from tiered_review.benchmark.runner import DEFAULT_CONCURRENCY, BenchmarkRow, run_benchmark
from tiered_review.core.errors import TieredReviewError
from tiered_review.factories import triage_service
from tiered_review.observability import configure_logging
from tiered_review.settings import (
    ClassifierSettings,
    GitHubSettings,
    LoggingSettings,
    load_settings,
)


def benchmark(
    dataset: Annotated[Path, typer.Argument(help="Labelled pull requests, one JSON per line.")],
    *,
    concurrency: Annotated[
        int, typer.Option(min=1, help="Pull requests triaged at once.")
    ] = DEFAULT_CONCURRENCY,
    max_false_simple: Annotated[
        float | None,
        typer.Option(min=0.0, max=1.0, help="Exit 1 when the false-simple rate is above this."),
    ] = None,
    cost_per_call: Annotated[
        float | None, typer.Option(min=0.0, help="Classifier price per call in USD.")
    ] = None,
    json_output: Annotated[
        Path | None, typer.Option("--json", help="Also write the report as JSON here.")
    ] = None,
    own_check: Annotated[str, typer.Option(help="The triage job's own check run.")] = (
        "tiered-review"
    ),
) -> None:
    """Triage labelled pull requests and report how often a complex one was called simple."""
    try:
        entries = parse_dataset(dataset.read_text(encoding="utf-8"), source=str(dataset))
        rows = _run(entries, concurrency=concurrency, own_check=own_check)
    except (OSError, TieredReviewError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    report = build_report(rows, cost_per_call_usd=cost_per_call)
    typer.echo(render_markdown(report), nl=False)
    if json_output is not None:
        json_output.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if max_false_simple is not None and exceeds_false_simple(report, max_false_simple):
        typer.echo(_over_limit(report, max_false_simple), err=True)
        raise typer.Exit(1)


def _run(
    entries: Sequence[BenchmarkEntry], *, concurrency: int, own_check: str
) -> tuple[BenchmarkRow, ...]:
    configure_logging(load_settings(LoggingSettings).format)
    github = load_settings(GitHubSettings)
    classifier = load_settings(ClassifierSettings)
    return asyncio.run(_triage_all(github, classifier, entries, concurrency, own_check))


async def _triage_all(
    github: GitHubSettings,
    classifier: ClassifierSettings,
    entries: Sequence[BenchmarkEntry],
    concurrency: int,
    own_check: str,
) -> tuple[BenchmarkRow, ...]:
    async with triage_service(github, classifier, own_check=own_check) as service:
        return await run_benchmark(service, entries, concurrency=concurrency)


def _over_limit(report: BenchmarkReport, limit: float) -> str:
    return f"false-simple rate {report.false_simple_rate:.1%} is above {limit:.1%}"
