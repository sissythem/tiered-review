"""Command-line entry point, installed as `tiered-review`."""

import json
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer
import yaml

from tiered_review.core.errors import InvalidConfigError
from tiered_review.core.policy import DEFAULT_RULES, PolicyRule
from tiered_review.core.repo_config import CONFIG_PATH, RepoConfig, parse_repo_config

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
