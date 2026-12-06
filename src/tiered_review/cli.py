"""Command-line entry point, installed as `tiered-review`."""

import asyncio
import json
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer
import yaml
from pydantic import BaseModel, ValidationError

from tiered_review.adapters.github.events import read_comment_event
from tiered_review.benchmark.command import benchmark
from tiered_review.core.commands import Action, CommentEvent
from tiered_review.core.decide import REVIEW_RATE_LIMITED
from tiered_review.core.errors import InvalidConfigError, TieredReviewError
from tiered_review.core.labels import TIER_LABELS, label_triaged
from tiered_review.core.models import Severity, Tier
from tiered_review.core.policy import DEFAULT_RULES, PolicyRule
from tiered_review.core.posting import PostRecord
from tiered_review.core.repo_config import CONFIG_PATH, RepoConfig, parse_repo_config
from tiered_review.core.reviewing import ReviewRecord
from tiered_review.core.tier import ClassifierOutage
from tiered_review.core.triage import TriageRecord
from tiered_review.factories import (
    command_service,
    labeller,
    post_service,
    review_service,
    triage_service,
)
from tiered_review.observability import configure_logging, log_outcome, run_context
from tiered_review.settings import (
    ClassifierSettings,
    GitHubSettings,
    LoggingSettings,
    PublisherSettings,
    ReviewerSettings,
    load_settings,
)

app = typer.Typer(add_completion=False)


@app.callback(invoke_without_command=True)
def main(
    context: typer.Context,
    show_version: Annotated[
        bool,
        typer.Option("--version", help="Print the installed version and exit."),
    ] = False,
) -> None:
    """Triage and review GitHub pull requests in proportion to their risk."""
    if show_version:
        typer.echo(version("tiered-review"))
        raise typer.Exit
    if context.invoked_subcommand is None:
        typer.echo(context.get_help())


@app.command("check-config")
def check_config(
    file: Annotated[Path, typer.Argument(help="Configuration file to validate.")] = Path(
        CONFIG_PATH
    ),
    paths: Annotated[
        list[str] | None,
        typer.Option("--path", help="Show whether this path rules out the simple tier."),
    ] = None,
) -> None:
    """Validate a configuration file and print the effective configuration."""
    text = file.read_text(encoding="utf-8") if file.is_file() else None
    if text is None:
        typer.echo(f"no config at {file}, defaults apply", err=True)
    try:
        config = parse_repo_config(text, source=str(file))
    except InvalidConfigError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    # The PyYAML stubs leave one parameter type of safe_dump unresolved.
    effective = yaml.safe_dump(  # pyright: ignore[reportUnknownMemberType]
        config.model_dump(mode="json"), sort_keys=False
    )
    typer.echo(effective, nl=False)
    for path in paths or ():
        typer.echo(f"{path}: {_path_verdict(config, path)}")


@app.command()
def schema() -> None:
    """Print the JSON schema of the configuration file."""
    typer.echo(json.dumps(RepoConfig.model_json_schema(), indent=2))


@app.command()
def triage(
    repository: Annotated[str, typer.Option(help="Repository as OWNER/NAME.")],
    number: Annotated[int, typer.Option(min=1, help="Pull request number.")],
    output: Annotated[Path, typer.Option(help="Where to write the record as JSON.")] = Path(
        "triage.json"
    ),
    own_check: Annotated[
        str, typer.Option(help="This job's own check run, which never blocks the simple tier.")
    ] = "tiered-review",
    step_summary: Annotated[
        Path | None, typer.Option(envvar="GITHUB_STEP_SUMMARY", hidden=True)
    ] = None,
) -> None:
    """Decide a pull request's tier and write the triage record. A skip is a success."""
    try:
        record = _triage(repository, number, own_check=own_check)
    except TieredReviewError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    output.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    typer.echo(_summary_line(record))
    note = _triage_note(record)
    if note is not None:
        typer.echo(note)
    if step_summary is not None:
        with step_summary.open("a", encoding="utf-8") as summary:
            summary.write(_step_summary(record, note))


def _triage(repository: str, number: int, *, own_check: str) -> TriageRecord:
    configure_logging(load_settings(LoggingSettings).format)
    github = load_settings(GitHubSettings)
    classifier = load_settings(ClassifierSettings)
    with run_context(repository, number):
        record = asyncio.run(_run_triage(github, classifier, repository, number, own_check))
        log_outcome(record)
    return record


async def _run_triage(
    github: GitHubSettings,
    classifier: ClassifierSettings,
    repository: str,
    number: int,
    own_check: str,
) -> TriageRecord:
    async with triage_service(github, classifier, own_check=own_check) as service:
        return await service.triage(repository, number)


def _outcome(record: TriageRecord) -> tuple[str, tuple[str, ...]]:
    if record.triage is not None:
        return record.triage.tier, record.triage.reasons
    return f"skipped ({record.skipped})", ()


def _summary_line(record: TriageRecord) -> str:
    outcome, reasons = _outcome(record)
    detail = f": {'; '.join(reasons)}" if reasons else ""
    return f"{record.snapshot.repository}#{record.snapshot.number} {outcome}{detail}"


def _triage_note(record: TriageRecord) -> str | None:
    if record.triage is None or ClassifierOutage.RATE_LIMITED not in record.triage.reasons:
        return None
    return f"note: {ClassifierOutage.RATE_LIMITED}, so the pull request takes the complex tier"


def _step_summary(record: TriageRecord, note: str | None) -> str:
    # The title is left out: it is the author's text, and the summary renders as markdown.
    outcome, reasons = _outcome(record)
    lines = (
        f"### tiered-review triage of {record.snapshot.repository}#{record.snapshot.number}",
        "",
        f"**{outcome}** at `{record.snapshot.head_sha[:7]}`",
        *(f"- {reason}" for reason in reasons),
        *(() if note is None else ("", f"> {note}")),
    )
    return "\n".join(lines) + "\n\n"


@app.command()
def review(
    triage_file: Annotated[Path, typer.Option("--triage", help="The triage record to review.")],
    output: Annotated[Path, typer.Option(help="Where to write the review record as JSON.")],
    workdir: Annotated[
        Path, typer.Option(help="The checkout of the pull request at the triaged head.")
    ] = Path(),
    full_review: Annotated[
        bool, typer.Option("--full-review", help="Review everything, ignoring the last run.")
    ] = False,
    step_summary: Annotated[
        Path | None, typer.Option(envvar="GITHUB_STEP_SUMMARY", hidden=True)
    ] = None,
) -> None:
    """Review the triaged pull request and write the review record. A failed review exits 0."""
    # The record carries a failed review, and the post step decides what it means.
    triaged = _load_triage(triage_file)
    try:
        record = _review(triaged, workdir, full_review=full_review)
    except TieredReviewError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    output.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    pull = f"{triaged.snapshot.repository}#{triaged.snapshot.number}"
    detail = f" ({record.error})" if record.error is not None else ""
    typer.echo(f"{pull} review {_review_outcome(record)}{detail}")
    if record.rate_limited:
        typer.echo(f"note: {REVIEW_RATE_LIMITED}")
    if step_summary is not None:
        with step_summary.open("a", encoding="utf-8") as summary:
            summary.write(_review_step_summary(pull, record))


def _load_triage(file: Path) -> TriageRecord:
    return _load_record(file, TriageRecord, "a triage record")


def _load_record[R: BaseModel](file: Path, model: type[R], noun: str) -> R:
    try:
        return model.model_validate_json(file.read_text(encoding="utf-8"))
    except OSError as error:
        typer.echo(f"cannot read {file}: {error.strerror}", err=True)
        raise typer.Exit(1) from error
    except ValidationError as error:
        # The details are left out: they would quote the record, pull request body included.
        typer.echo(f"{file} is not {noun} ({error.error_count()} errors)", err=True)
        raise typer.Exit(1) from error


def _review(triaged: TriageRecord, workdir: Path, *, full_review: bool) -> ReviewRecord:
    # Tools run with the checkout as their working directory, so a relative path would be
    # joined onto itself.
    workdir = workdir.resolve()
    configure_logging(load_settings(LoggingSettings).format)
    settings = load_settings(ReviewerSettings)
    service = review_service(settings, triaged.config.models, workdir=workdir)
    return asyncio.run(service.review(triaged, workdir, full_review=full_review))


def _review_outcome(record: ReviewRecord) -> str:
    if record.leaks:
        return f"{record.run}: {len(record.leaks)} possible secrets"
    if record.report is None:
        return str(record.run)
    counts = Counter(finding.severity for finding in record.report.findings)
    by_severity = ", ".join(f"{counts[severity]} {severity}" for severity in Severity)
    return f"{record.run}: {by_severity}, cost ${record.report.cost_usd:.2f}"


def _review_step_summary(pull: str, record: ReviewRecord) -> str:
    # The error is left out: it can quote the reviewer's output, and the summary renders as
    # markdown. The job's own output has it.
    lines = (
        f"### tiered-review review of {pull}",
        "",
        f"**{_review_outcome(record)}** at `{record.head_sha[:7]}`",
        *(("", f"> {REVIEW_RATE_LIMITED}") if record.rate_limited else ()),
    )
    return "\n".join(lines) + "\n\n"


@app.command()
def post(
    triage_file: Annotated[Path, typer.Option("--triage", help="The triage record.")],
    review_file: Annotated[
        Path | None, typer.Option("--review", help="The review record; absent for triage only.")
    ] = None,
    check_name: Annotated[str, typer.Option(help="This job's own check run.")] = "tiered-review",
    step_summary: Annotated[
        Path | None, typer.Option(envvar="GITHUB_STEP_SUMMARY", hidden=True)
    ] = None,
) -> None:
    """Publish the outcome on the pull request. A stale head and shadow mode are successes."""
    triaged = _load_triage(triage_file)
    reviewed = (
        None if review_file is None else _load_record(review_file, ReviewRecord, "a review record")
    )
    try:
        record = _post(triaged, reviewed, check_name=check_name)
    except TieredReviewError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    pull = f"{triaged.snapshot.repository}#{triaged.snapshot.number}"
    typer.echo(f"{pull} {_post_outcome(record)}")
    if step_summary is not None:
        with step_summary.open("a", encoding="utf-8") as summary:
            summary.write(_post_step_summary(pull, record))


def _post(triaged: TriageRecord, reviewed: ReviewRecord | None, *, check_name: str) -> PostRecord:
    configure_logging(load_settings(LoggingSettings).format)
    github = load_settings(GitHubSettings)
    publisher = load_settings(PublisherSettings)
    with run_context(triaged.snapshot.repository, triaged.snapshot.number):
        return asyncio.run(_run_post(github, publisher, triaged, reviewed, check_name))


async def _run_post(
    github: GitHubSettings,
    publisher: PublisherSettings,
    triaged: TriageRecord,
    reviewed: ReviewRecord | None,
    check_name: str,
) -> PostRecord:
    async with post_service(github, publisher, check_name=check_name) as service:
        return await service.post(triaged, reviewed)


def _post_outcome(record: PostRecord) -> str:
    if record.stale:
        return "stale: a newer commit arrived, nothing written"
    if record.outcome is None:
        return "skipped"
    outcome = record.outcome
    parts = (
        str(outcome.conclusion),
        "approved" if outcome.approve else "not approved",
        f"{record.kept_findings} findings posted, {record.dropped_findings} dropped",
        *(() if record.merge is None else (record.merge,)),
        *(() if outcome.publish else ("shadow: nothing written",)),
    )
    return ", ".join(parts)


def _post_step_summary(pull: str, record: PostRecord) -> str:
    lines = [f"### tiered-review post to {pull}", "", f"**{_post_outcome(record)}**"]
    if record.outcome is not None:
        lines += (f"- {reason}" for reason in record.outcome.reasons)
    if record.comment_url is not None:
        lines += ["", f"[Walkthrough]({record.comment_url})"]
    # Shadow wrote nothing, so the summary is the only place to read what would have been.
    if record.outcome is not None and not record.outcome.publish and record.walkthrough:
        lines += ["", "#### Would-be walkthrough", "", record.walkthrough]
    return "\n".join(lines) + "\n\n"


@app.command()
def label(
    triage_file: Annotated[Path, typer.Option("--triage", help="The triage record.")],
) -> None:
    """Label the pull request with its tier. A skip and shadow mode write nothing."""
    triaged = _load_triage(triage_file)
    try:
        tier = _label(triaged)
    except TieredReviewError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    pull = f"{triaged.snapshot.repository}#{triaged.snapshot.number}"
    typer.echo(f"{pull} {'nothing labelled' if tier is None else f'labelled {TIER_LABELS[tier]}'}")


def _label(triaged: TriageRecord) -> Tier | None:
    configure_logging(load_settings(LoggingSettings).format)
    github = load_settings(GitHubSettings)
    publisher = load_settings(PublisherSettings)
    with run_context(triaged.snapshot.repository, triaged.snapshot.number):
        return asyncio.run(_run_label(github, publisher, triaged))


async def _run_label(
    github: GitHubSettings, publisher: PublisherSettings, triaged: TriageRecord
) -> Tier | None:
    async with labeller(github, publisher) as labels:
        return await label_triaged(labels, triaged)


@app.command()
def command(
    event_path: Annotated[
        Path,
        typer.Option(
            envvar="GITHUB_EVENT_PATH",
            exists=True,
            dir_okay=False,
            help="The issue_comment event as JSON.",
        ),
    ],
    output: Annotated[
        Path | None, typer.Option(envvar="GITHUB_OUTPUT", help="Where to append the outputs.")
    ] = None,
) -> None:
    """Act on an `@tiered-review` comment and write `action` and `number` for the workflow."""
    try:
        event = read_comment_event(event_path.read_bytes())
        action = _command(event)
    except TieredReviewError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    lines = f"action={action}\nnumber={event.number}\n"
    typer.echo(lines, nl=False)
    if output is not None:
        with output.open("a", encoding="utf-8") as outputs:
            outputs.write(lines)


def _command(event: CommentEvent) -> Action:
    configure_logging(load_settings(LoggingSettings).format)
    github = load_settings(GitHubSettings)
    publisher = load_settings(PublisherSettings)
    return asyncio.run(_run_command(github, publisher, event))


async def _run_command(
    github: GitHubSettings, publisher: PublisherSettings, event: CommentEvent
) -> Action:
    async with command_service(github, publisher) as service:
        return await service.run(event)


def _path_verdict(config: RepoConfig, path: str) -> str:
    sources: tuple[tuple[str, tuple[PolicyRule, ...]], ...] = (
        ("default", DEFAULT_RULES),
        ("repository", config.policy.rules),
    )
    for origin, rules in sources:
        rule = next((rule for rule in rules if rule.matches(path)), None)
        if rule is not None:
            return f"disqualified by {origin} rule ({rule.reason})"
    return "simple-eligible"


app.command()(benchmark)
