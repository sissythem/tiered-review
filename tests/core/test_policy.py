import pytest
from pydantic import ValidationError

from tests.builders import changed_file
from tiered_review.core.policy import Disqualifier, Policy, PolicyRule

DEFAULTS = Policy.with_repository_rules()


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (".github/workflows/ci.yml", "CI and automation config"),
        (".github/tiered-review.yml", "CI and automation config"),
        (".gitlab-ci.yml", "CI and automation config"),
        (".pre-commit-config.yaml", "CI and automation config"),
        ("docs/CODEOWNERS", "code ownership"),
        ("Dockerfile", "containers"),
        ("services/api/Dockerfile.dev", "containers"),
        ("docker-compose.yaml", "containers"),
        ("infra/main.tf", "infrastructure and deployment"),
        ("charts/helm/values.yaml", "infrastructure and deployment"),
        ("src/app/auth/tokens.py", "authentication, permissions or secrets"),
        ("src/app/OAuth.py", "authentication, permissions or secrets"),
        ("config/.env.production", "authentication, permissions or secrets"),
        ("src/app/db/migrations/0002_add_index.py", "database migrations or schema"),
        ("schema.sql", "database migrations or schema"),
        ("pyproject.toml", "dependencies"),
        ("web/package-lock.json", "dependencies"),
        ("go.sum", "dependencies"),
    ],
)
def test_a_risky_path_is_disqualified_with_its_reason(path: str, reason: str):
    assert DEFAULTS.disqualifiers([changed_file(path)]) == (Disqualifier(path=path, reason=reason),)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/guide.md",
        "src/app/widgets.py",
        "tests/test_widgets.py",
        "src/app/github_client.py",
        "web/src/components/Button.tsx",
    ],
)
def test_an_ordinary_path_is_not_disqualified(path: str):
    assert DEFAULTS.disqualifiers([changed_file(path)]) == ()


def test_matching_ignores_case():
    assert DEFAULTS.disqualifiers([changed_file("DOCKERFILE")])


def test_a_rename_is_judged_by_its_old_path_too():
    moved_out = changed_file("scripts/ci.yml", previous_path=".github/workflows/ci.yml")

    assert DEFAULTS.disqualifiers([moved_out]) == (
        Disqualifier(path=".github/workflows/ci.yml", reason="CI and automation config"),
    )


def test_each_disqualified_file_is_reported_once_with_the_first_matching_reason():
    # `.github/auth.yml` matches both the CI rule and the auth rule; CI comes first.
    files = [changed_file(".github/auth.yml"), changed_file("README.md"), changed_file("go.mod")]

    assert [d.path for d in DEFAULTS.disqualifiers(files)] == [".github/auth.yml", "go.mod"]
    assert DEFAULTS.disqualifiers(files)[0].reason == "CI and automation config"


def test_repository_rules_add_to_the_defaults():
    billing = PolicyRule(patterns=("src/billing/**",), reason="moves money")
    policy = Policy.with_repository_rules([billing])

    assert policy.disqualifiers([changed_file("src/billing/invoice.py")]) == (
        Disqualifier(path="src/billing/invoice.py", reason="moves money"),
    )
    assert policy.disqualifiers([changed_file("Dockerfile")])


@pytest.mark.parametrize("patterns", [(), ("",), ("/src/**",)])
def test_a_rule_needs_relative_non_empty_patterns(patterns: tuple[str, ...]):
    with pytest.raises(ValidationError):
        PolicyRule(patterns=patterns, reason="anything")
