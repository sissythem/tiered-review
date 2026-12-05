from importlib.metadata import version

from typer.testing import CliRunner

from tiered_review.cli import app

runner = CliRunner()


def test_version_prints_the_installed_package_version():
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("tiered-review")


def test_no_arguments_shows_help_instead_of_doing_anything():
    result = runner.invoke(app, [])

    assert "Usage" in result.output
