"""Keeps secrets in the checkout away from the review model: a gitleaks scan, then a sweep."""

import os
import re
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from tiered_review.adapters.claude_code import CommandRunner, CompletedRun
from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.models import SecretLeak, SecretScanResult

# A leading "!" keeps a file that an earlier pattern would remove, as in a .gitignore.
SENSITIVE_PATTERNS = (
    ".env",
    ".env.*",
    "!.env.example",
    "*.pem",
    "*.key",
    "id_rsa*",
    "*.p12",
    "*.pfx",
    ".npmrc",
    ".pypirc",
    "credentials*.json",
)
# The default rules only. Without this, a .gitleaks.toml in the pull request could allowlist
# its own secrets, as gitleaks otherwise reads one from the scanned tree.
_DEFAULT_RULES = "[extend]\nuseDefault = true\n"
_INHERITED_VARIABLES = ("PATH", "HOME")
_SHA = re.compile(r"[0-9a-f]{7,64}")
_STDERR_TAIL = 300


class _Leak(BaseModel):
    # Secret and Match are left out on purpose, redacted or not.
    model_config = ConfigDict(extra="ignore", frozen=True)

    file: Annotated[str, Field(alias="File", min_length=1)]
    start_line: Annotated[int, Field(alias="StartLine", ge=1)]
    rule_id: Annotated[str, Field(alias="RuleID", min_length=1)]


_REPORT: TypeAdapter[list[_Leak]] = TypeAdapter(list[_Leak])


def build_argv(
    *, gitleaks_bin: str, workdir: Path, base_sha: str, head_sha: str
) -> tuple[str, ...]:
    """The gitleaks command that scans only the commits the pull request adds."""
    for sha in (base_sha, head_sha):
        # git log splits the options on whitespace, so anything else could smuggle in a flag.
        if not _SHA.fullmatch(sha):
            raise ValueError(f"not a commit sha: {sha!r}")
    # Pointing gitleaks at .git rather than the working tree stops it reading the
    # .gitleaksignore that the pull request controls.
    git_dir = str(workdir / ".git")
    return (
        gitleaks_bin,
        "git",
        git_dir,
        f"--log-opts={base_sha}..{head_sha}",
        "--report-format",
        "json",
        "--report-path",
        "-",
        "--redact",
        "--no-banner",
        "--no-color",
        "--exit-code",
        "0",
        "--log-level",
        "error",
        "--ignore-gitleaks-allow",
        "--gitleaks-ignore-path",
        git_dir,
    )


class GitleaksScanner:
    """Implements SecretScanner with the gitleaks CLI."""

    def __init__(
        self,
        runner: CommandRunner,
        *,
        gitleaks_bin: str = "gitleaks",
        timeout_seconds: float = 60,
        environ: Mapping[str, str] = os.environ,
    ) -> None:
        self._runner = runner
        self._gitleaks_bin = gitleaks_bin
        self._timeout = timeout_seconds
        self._environ = environ

    async def scan(self, workdir: Path, base_sha: str, head_sha: str) -> SecretScanResult:
        argv = build_argv(
            gitleaks_bin=self._gitleaks_bin, workdir=workdir, base_sha=base_sha, head_sha=head_sha
        )
        environment = {n: self._environ[n] for n in _INHERITED_VARIABLES if n in self._environ}
        environment["GITLEAKS_CONFIG_TOML"] = _DEFAULT_RULES
        with _scanner_errors():
            run = await self._runner.run(argv, cwd=workdir, env=environment, timeout=self._timeout)
        return _parse(run)


@contextmanager
def _scanner_errors() -> Generator[None]:
    """Name the scanner, not the shared runner's default dependency, as the one that failed."""
    try:
        yield
    except UpstreamTimeoutError as error:
        raise UpstreamTimeoutError(Dependency.SECRET_SCANNER, _message(error)) from error
    except UpstreamError as error:
        raise UpstreamError(Dependency.SECRET_SCANNER, _message(error)) from error


def _message(error: UpstreamError) -> str:
    return str(error).removeprefix(f"{error.dependency}: ")


def _parse(run: CompletedRun) -> SecretScanResult:
    # At error level gitleaks writes nothing to stderr on success. A bad commit range is
    # reported there while it still prints an empty report and exits 0.
    stderr = run.stderr.strip()
    if run.exit_code != 0 or stderr:
        tail = stderr[-_STDERR_TAIL:] or "no stderr"
        raise UpstreamError(
            Dependency.SECRET_SCANNER, f"gitleaks failed (exit {run.exit_code}): {tail}"
        )
    try:
        leaks = _REPORT.validate_json(run.stdout)
    except ValidationError as error:
        # The output is not quoted: it could hold a secret if redaction ever failed.
        raise MalformedResponseError(
            Dependency.SECRET_SCANNER,
            f"gitleaks printed no usable report ({error.error_count()} errors)",
        ) from error
    return SecretScanResult(
        leaks=tuple(
            SecretLeak(path=leak.file, line=leak.start_line, rule=leak.rule_id) for leak in leaks
        )
    )


def remove_sensitive_files(
    workdir: Path, patterns: Sequence[str] = SENSITIVE_PATTERNS
) -> tuple[str, ...]:
    """Delete files in the checkout whose names match the patterns; return their relative paths.

    The walk never follows a symlink and unlink removes a link rather than its target, so
    nothing outside workdir is touched. .git is skipped: the scanner still needs it.
    """
    root = workdir.resolve()
    keep = [pattern[1:].lower() for pattern in patterns if pattern.startswith("!")]
    remove = [pattern.lower() for pattern in patterns if not pattern.startswith("!")]
    removed: list[str] = []
    for directory, dirnames, filenames in root.walk():
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in filenames:
            if _matches(name, remove) and not _matches(name, keep):
                path = directory / name
                path.unlink()
                removed.append(path.relative_to(root).as_posix())
    return tuple(sorted(removed))


def _matches(name: str, patterns: Sequence[str]) -> bool:
    # Case-insensitive, so .ENV is caught on case-sensitive file systems as well.
    lowered = name.lower()
    return any(fnmatchcase(lowered, pattern) for pattern in patterns)
