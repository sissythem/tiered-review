"""Command-line entry point, installed as `tiered-review`."""

from importlib.metadata import version
from typing import Annotated

import typer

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
