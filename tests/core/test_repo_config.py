import pytest

from tests.builders import changed_file
from tiered_review.core.errors import InvalidConfigError
from tiered_review.core.gates import GateSettings, ThreadGate
from tiered_review.core.policy import Disqualifier, Policy, PolicyRule
from tiered_review.core.repo_config import (
    Mode,
    PolicyConfig,
    RepoConfig,
    ReviewModels,
    parse_repo_config,
)
from tiered_review.core.tier import TierSettings

FULL = """
version: 1
mode: approve
context: Payments service; money handling lives in src/ledger.
policy:
  rules:
    - reason: ledger code
      patterns: ["src/ledger/**"]
gates:
  draft: false
  unresolved_threads: all
  failed_checks: true
tier:
  threshold: 0.9
  max_changed_lines: 50
models:
  simple: claude-sonnet-5-5
  complex: claude-opus-5-5
  verifier: claude-haiku-5-5
"""


@pytest.mark.parametrize("text", [None, "", "\n# nothing yet\n", "null"])
def test_no_file_or_an_empty_one_gives_the_careful_defaults(text: str | None):
    config = parse_repo_config(text)

    assert config == RepoConfig()
    assert config.mode is Mode.SHADOW


def test_every_field_is_read_from_a_full_file():
    assert parse_repo_config(FULL) == RepoConfig(
        mode=Mode.APPROVE,
        context="Payments service; money handling lives in src/ledger.",
        policy=PolicyConfig(rules=(PolicyRule(reason="ledger code", patterns=("src/ledger/**",)),)),
        gates=GateSettings(draft=False, unresolved_threads=ThreadGate.ALL),
        tier=TierSettings(threshold=0.9, max_changed_lines=50),
        models=ReviewModels(),
    )


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("mode: shadow\nauto_approve: true\n", "auto_approve: Extra inputs are not permitted"),
        ("version: 2\n", "version: Input should be 1"),
        ("tier:\n  threshold: 1.5\n", "tier.threshold"),
        ("mode: [unclosed\n", "not valid YAML"),
        ("- mode: shadow\n", "expected a mapping, got list"),
        ("just text\n", "expected a mapping, got str"),
    ],
)
def test_an_invalid_file_is_rejected_naming_the_file_and_the_problem(text: str, problem: str):
    with pytest.raises(InvalidConfigError) as raised:
        parse_repo_config(text, source="repo/.github/tiered-review.yml")

    assert str(raised.value).startswith("repo/.github/tiered-review.yml: ")
    assert problem in str(raised.value)


@pytest.mark.parametrize("text", ["version: 2\n", "mode: [unclosed\n"])
def test_a_rejected_file_keeps_the_underlying_error_as_its_cause(text: str):
    with pytest.raises(InvalidConfigError) as raised:
        parse_repo_config(text)

    assert raised.value.__cause__ is not None


@pytest.mark.parametrize(
    ("mode", "other", "allowed"),
    [
        (Mode.SHADOW, Mode.SHADOW, True),
        (Mode.SHADOW, Mode.COMMENT, False),
        (Mode.COMMENT, Mode.SHADOW, True),
        (Mode.COMMENT, Mode.APPROVE, False),
        (Mode.APPROVE, Mode.COMMENT, True),
        (Mode.APPROVE, Mode.AUTOMERGE, False),
        (Mode.AUTOMERGE, Mode.APPROVE, True),
        (Mode.AUTOMERGE, Mode.AUTOMERGE, True),
    ],
)
def test_each_mode_allows_itself_and_every_mode_before_it(mode: Mode, other: Mode, allowed: bool):
    assert mode.allows(other) is allowed


def test_repository_rules_extend_the_default_policy():
    policy = Policy.with_repository_rules(parse_repo_config(FULL).policy.rules)
    files = [changed_file("src/ledger/balance.py"), changed_file(".github/workflows/ci.yml")]

    assert policy.disqualifiers(files) == (
        Disqualifier(path="src/ledger/balance.py", reason="ledger code"),
        Disqualifier(path=".github/workflows/ci.yml", reason="CI and automation config"),
    )
