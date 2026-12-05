"""Paths whose change rules out the simple tier, whatever the classifier says.

The classifier can be confidently wrong, and a prompt injection can push it towards "safe".
These rules are the part of triage the pull request cannot argue with.
"""

from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Annotated

from pydantic import Field, field_validator

from tiered_review.core.models import ChangedFile, Schema

Pattern = Annotated[str, Field(min_length=1, description="Glob matched against the whole path")]


class PolicyRule(Schema):
    patterns: Annotated[tuple[Pattern, ...], Field(min_length=1)]
    reason: Annotated[str, Field(min_length=1)]

    @field_validator("patterns")
    @classmethod
    def _patterns_are_relative(cls, patterns: tuple[str, ...]) -> tuple[str, ...]:
        absolute = [pattern for pattern in patterns if pattern.startswith("/")]
        if absolute:
            raise ValueError(f"patterns are matched against repository paths: {absolute}")
        return patterns

    def matches(self, path: str) -> bool:
        candidate = PurePosixPath(path)
        return any(candidate.full_match(pattern, case_sensitive=False) for pattern in self.patterns)


class Disqualifier(Schema):
    path: str
    reason: str


DEFAULT_RULES: tuple[PolicyRule, ...] = (
    PolicyRule(
        reason="CI and automation config",
        patterns=(
            ".github/**",
            ".gitlab-ci.yml",
            ".gitlab/**",
            ".circleci/**",
            "**/Jenkinsfile",
            "azure-pipelines.yml",
            ".pre-commit-config.yaml",
        ),
    ),
    PolicyRule(reason="code ownership", patterns=("**/CODEOWNERS",)),
    PolicyRule(
        reason="containers",
        patterns=("**/Dockerfile*", "**/*.dockerfile", "**/*compose*.yml", "**/*compose*.yaml"),
    ),
    PolicyRule(
        reason="infrastructure and deployment",
        patterns=(
            "**/*.tf",
            "**/*.tfvars",
            "**/terraform/**",
            "**/helm/**",
            "**/k8s/**",
            "**/kubernetes/**",
            "**/deploy/**",
            "**/deployment/**",
        ),
    ),
    PolicyRule(
        reason="authentication, permissions or secrets",
        patterns=(
            *(
                pattern
                for name in ("*auth*", "*permission*", "*secret*", "*credential*")
                for pattern in (f"**/{name}", f"**/{name}/**")
            ),
            "**/.env*",
        ),
    ),
    PolicyRule(
        reason="database migrations or schema",
        patterns=("**/migrations/**", "**/alembic/**", "**/*.sql"),
    ),
    PolicyRule(
        reason="dependencies",
        patterns=(
            "**/pyproject.toml",
            "**/requirements*.txt",
            "**/setup.py",
            "**/setup.cfg",
            "**/uv.lock",
            "**/poetry.lock",
            "**/package.json",
            "**/package-lock.json",
            "**/yarn.lock",
            "**/pnpm-lock.yaml",
            "**/go.mod",
            "**/go.sum",
            "**/Cargo.toml",
            "**/Cargo.lock",
            "**/Gemfile",
            "**/Gemfile.lock",
        ),
    ),
)


class Policy(Schema):
    rules: tuple[PolicyRule, ...]

    @classmethod
    def with_repository_rules(cls, repository_rules: Iterable[PolicyRule] = ()) -> Policy:
        """The defaults plus a repository's own rules. A repository can add rules, never remove."""
        return cls(rules=(*DEFAULT_RULES, *repository_rules))

    def disqualifiers(self, files: Iterable[ChangedFile]) -> tuple[Disqualifier, ...]:
        """One disqualifier per path that matches a rule, citing the first rule it matches.

        A rename counts under both names, so moving a workflow out of `.github/` still counts.
        """
        found: list[Disqualifier] = []
        for file in files:
            for path in _paths_of(file):
                reason = self._first_reason(path)
                if reason is not None:
                    found.append(Disqualifier(path=path, reason=reason))
        return tuple(found)

    def _first_reason(self, path: str) -> str | None:
        return next((rule.reason for rule in self.rules if rule.matches(path)), None)


def _paths_of(file: ChangedFile) -> tuple[str, ...]:
    if file.previous_path is None or file.previous_path == file.path:
        return (file.path,)
    return (file.path, file.previous_path)
