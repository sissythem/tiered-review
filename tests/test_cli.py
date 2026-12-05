import json
from importlib.metadata import version
from pathlib import Path

import yaml
from typer.testing import CliRunner

from tiered_review.cli import app

runner = CliRunner()

SCHEMA_FILE = Path(__file__).parents[1] / "schema" / "tiered-review.schema.json"


def write_config(directory: Path, text: str) -> Path:
    file = directory / "tiered-review.yml"
    file.write_text(text, encoding="utf-8")
    return file


def test_version_prints_the_installed_package_version():
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("tiered-review")


def test_no_arguments_shows_help_instead_of_doing_anything():
    result = runner.invoke(app, [])

    assert "Usage" in result.output


def test_check_config_prints_the_effective_config_with_defaults_filled_in(tmp_path: Path):
    file = write_config(tmp_path, "mode: comment\n")

    result = runner.invoke(app, ["check-config", str(file)])

    assert result.exit_code == 0
    effective = yaml.safe_load(result.stdout)
    assert effective["mode"] == "comment"
    assert effective["tier"] == {"threshold": 0.8, "max_changed_lines": 200}


def test_check_config_rejects_an_invalid_file_on_stderr(tmp_path: Path):
    file = write_config(tmp_path, "version: 2\n")

    result = runner.invoke(app, ["check-config", str(file)])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert f"{file}: version" in result.stderr


def test_check_config_reports_a_missing_file_and_uses_the_defaults(tmp_path: Path):
    result = runner.invoke(app, ["check-config", str(tmp_path / "absent.yml")])

    assert result.exit_code == 0
    assert "no config" in result.stderr
    assert yaml.safe_load(result.stdout)["mode"] == "shadow"


def test_check_config_says_which_rule_disqualifies_each_path(tmp_path: Path):
    file = write_config(
        tmp_path, "policy:\n  rules:\n    - reason: ledger code\n      patterns: [src/ledger/**]\n"
    )
    paths = ["Dockerfile", "src/ledger/balance.py", "README.md"]

    result = runner.invoke(
        app, ["check-config", str(file), *(arg for path in paths for arg in ("--path", path))]
    )

    assert result.exit_code == 0
    assert result.stdout.splitlines()[-3:] == [
        "Dockerfile: disqualified by default rule (containers)",
        "src/ledger/balance.py: disqualified by repository rule (ledger code)",
        "README.md: simple-eligible",
    ]


def test_committed_schema_matches_the_generated_one():
    result = runner.invoke(app, ["schema"])

    assert result.exit_code == 0
    assert json.loads(SCHEMA_FILE.read_text(encoding="utf-8")) == json.loads(result.stdout), (
        "schema/tiered-review.schema.json is out of date; run "
        "`uv run tiered-review schema > schema/tiered-review.schema.json`"
    )
