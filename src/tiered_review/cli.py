"""Command-line entry point, installed as `tiered-review`."""

import asyncio
import json
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer
import yaml

from tiered_review.core.errors import InvalidConfigError, TieredReviewError
from tiered_review.core.policy import DEFAULT_RULES, PolicyRule
from tiered_review.core.repo_config import CONFIG_PATH, RepoConfig, parse_repo_config
from tiered_review.core.triage import TriageRecord
from tiered_review.factories import triage_service
from tiered_review.observability import configure_logging, log_outcome, run_context
from tiered_review.settings import (
    ClassifierSettings,
    GitHubSettings,
    LoggingSettings,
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
    if step_summary is not None:
        with step_summary.open("a", encoding="utf-8") as summary:
            summary.write(_step_summary(record))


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


def _step_summary(record: TriageRecord) -> str:
    # The title is left out: it is the author's text, and the summary renders as markdown.
    outcome, reasons = _outcome(record)
    lines = (
        f"### tiered-review triage of {record.snapshot.repository}#{record.snapshot.number}",
        "",
        f"**{outcome}** at `{record.snapshot.head_sha[:7]}`",
        *(f"- {reason}" for reason in reasons),
    )
    return "\n".join(lines) + "\n\n"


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
