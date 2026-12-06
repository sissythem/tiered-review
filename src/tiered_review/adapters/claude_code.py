"""Reviews a pull request by running Claude Code headless with the tiered-review plugin."""

import json
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from tiered_review.adapters.process import CommandRunner, CompletedRun
from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    RateLimitedError,
    UpstreamError,
)
from tiered_review.core.exfiltration import contains_secret
from tiered_review.core.models import (
    Dimension,
    Finding,
    PullRequestSnapshot,
    ReviewReport,
    ReviewRequest,
    Tier,
)
from tiered_review.core.redaction import redact_secrets

# The agent reads the checkout, the git history and the two variables holding the pull
# request's text, nothing more. `Read` rules also govern Grep and Glob, whose own path rules
# Claude Code does not match. The plugin's rubrics are reached through `--add-dir`.
# The built-in tools that exist in the session; ALLOWED_TOOLS narrows what they may do.
BUILTIN_TOOLS = "Read,Grep,Glob,Bash,Agent"

ALLOWED_TOOLS = (
    "Read(./**)",
    "Bash(git diff *)",
    "Bash(git log *)",
    "Bash(git show *)",
    "Bash(git blame *)",
    "Bash(printenv TIERED_REVIEW_PR_TITLE)",
    "Bash(printenv TIERED_REVIEW_PR_BODY)",
    "Agent",
)
# Deny beats allow, and Claude Code also applies `Read` denials to the shell commands it
# recognises as reading files, such as `cat`. /proc holds every process's environment, and
# with it the API key. `~` is the throwaway home `review` creates, not the runner's.
DISALLOWED_TOOLS = (
    "WebFetch",
    "WebSearch",
    "Write",
    "Edit",
    "Read(//proc/**)",
    "Read(//sys/**)",
    "Read(//etc/**)",
    "Read(~/**)",
    "Bash(env *)",
    "Bash(printenv)",
    "Bash(printenv ANTHROPIC_API_KEY)",
)
# Makes the file tools, and the read-only shell commands Claude Code runs unprompted, refuse
# any path outside the working directories, whatever the rules above say.
SETTINGS = json.dumps(
    {"permissions": {"blockReadsOutsideWorkingDirectories": True}}, separators=(",", ":")
)
# dontAsk denies every call no allow rule covers, as nobody is there to answer a prompt.
PERMISSION_MODE = "dontAsk"
# Only these reach the agent: an allow list, so GitHub, Actions and classifier tokens stay
# out. The agent reads untrusted code and text, and anything in its environment could be
# exfiltrated. The Anthropic key is the one secret it cannot run without.
_INHERITED_VARIABLES = ("PATH", "ANTHROPIC_API_KEY")
# The inherited variables whose values must never come back out of the agent.
_SECRET_VARIABLES = ("ANTHROPIC_API_KEY",)
_STDERR_TAIL = 500
_REASON_LIMIT = 300
# 429 is the API's rate limit and 529 its overload. Claude Code has already retried both by the
# time a run fails on one, so the review is not run again.
_RATE_LIMIT_STATUSES = frozenset({429, 529})
# Matched only against a failed run's own error text, never a review's result, where the same
# words could be a finding about the reviewed code.
_RATE_LIMITED = re.compile(
    r"rate_limit_error|overloaded_error|\brate[ -]limit(?:ed|s)?\b"
    r"|\bAPI Error: (?:Repeated )?(?:429|529)\b|Request rejected \(429\)"
    r"|temporarily limiting requests",
    re.IGNORECASE,
)
_RATE_LIMITED_PREFIX = "Anthropic API rate-limited or overloaded"
_FENCED = re.compile(r"\A```(?:json)?[ \t]*\n(?P<body>.*)\n```\Z", re.DOTALL)


def build_argv(
    *,
    claude_bin: str,
    plugin_dir: Path,
    model: str,
    max_turns: int,
    request: ReviewRequest,
) -> tuple[str, ...]:
    """The headless Claude Code command that runs the plugin's review orchestrator."""
    snapshot = request.snapshot
    base = request.review_base or snapshot.base_sha
    prompt = f"/tiered-review:review-pr {base} {snapshot.head_sha} {request.tier}"
    # The tool lists take several values, so each is followed by another option.
    return (
        claude_bin,
        "-p",
        prompt,
        "--allowedTools",
        *ALLOWED_TOOLS,
        "--disallowedTools",
        *DISALLOWED_TOOLS,
        "--output-format",
        "json",
        # Restricted mode ignores the checkout's settings and confines the file tools to the
        # working directories; the checkout belongs to the pull request's author. Bare mode
        # would also skip hooks, but it offers only Bash, Edit and Read, so no subagents.
        "--restricted",
        "--strict-mcp-config",
        "--tools",
        BUILTIN_TOOLS,
        "--no-session-persistence",
        "--plugin-dir",
        str(plugin_dir),
        "--add-dir",
        str(plugin_dir),
        "--settings",
        SETTINGS,
        "--model",
        model,
        "--max-turns",
        str(max_turns),
        "--permission-mode",
        PERMISSION_MODE,
    )


def build_environment(
    inherited: Mapping[str, str], snapshot: PullRequestSnapshot, *, home: Path
) -> dict[str, str]:
    """A minimal environment: what the CLI needs to run, plus the pull request's text.

    `home` replaces the runner's home, whose dotfiles and runner directories the agent has no
    business reading. It also keeps the `~/**` deny rule clear of a checkout under the home.
    """
    environment = {name: inherited[name] for name in _INHERITED_VARIABLES if name in inherited}
    environment["HOME"] = str(home)
    environment["TIERED_REVIEW_PR_TITLE"] = snapshot.title
    environment["TIERED_REVIEW_PR_BODY"] = snapshot.body
    return environment


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    is_error: bool
    subtype: str = ""
    result: str | None = None
    api_error_status: int | None = None
    errors: tuple[str, ...] = ()
    total_cost_usd: Annotated[float, Field(ge=0.0)]


class _Review(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    findings: tuple[Finding, ...]
    dimensions: tuple[Dimension, ...]


class _Failure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    error: Annotated[str, Field(min_length=1)]


_OUTCOME: TypeAdapter[_Review | _Failure] = TypeAdapter(_Review | _Failure)


class ClaudeCodeReviewer:
    """Implements Reviewer. Each tier has its own model and turn cap."""

    def __init__(
        self,
        runner: CommandRunner,
        *,
        workdir: Path,
        plugin_dir: Path,
        models: Mapping[Tier, str],
        max_turns: Mapping[Tier, int],
        timeout_seconds: float,
        claude_bin: str = "claude",
        environ: Mapping[str, str] = os.environ,
    ) -> None:
        for name, table in (("models", models), ("max_turns", max_turns)):
            missing = set(Tier) - table.keys()
            if missing:
                raise ValueError(f"{name} has no entry for {sorted(missing)}")
        self._runner = runner
        self._workdir = workdir
        self._plugin_dir = plugin_dir
        self._models = dict(models)
        self._max_turns = dict(max_turns)
        self._timeout = timeout_seconds
        self._claude_bin = claude_bin
        self._environ = environ

    async def review(self, request: ReviewRequest) -> ReviewReport:
        model = self._models[request.tier]
        argv = build_argv(
            claude_bin=self._claude_bin,
            plugin_dir=self._plugin_dir,
            model=model,
            max_turns=self._max_turns[request.tier],
            request=request,
        )
        with tempfile.TemporaryDirectory(prefix="tiered-review-home-") as home:
            environment = build_environment(self._environ, request.snapshot, home=Path(home))
            run = await self._runner.run(
                argv, cwd=self._workdir, env=environment, timeout=self._timeout
            )
        _refuse_leaked_secrets(run, environment)
        envelope = _envelope(run)
        review = _review(envelope)
        return ReviewReport(findings=review.findings, model=model, cost_usd=envelope.total_cost_usd)


def _refuse_leaked_secrets(run: CompletedRun, environment: Mapping[str, str]) -> None:
    """Fail the review if anything the agent printed carries a secret it was given.

    Checked before the output is read, so neither a finding nor an error message built from it
    can carry the secret onwards. The error names no text from the output.
    """
    secrets = [environment[name] for name in _SECRET_VARIABLES if name in environment]
    if contains_secret(f"{run.stdout}\n{run.stderr}", secrets):
        raise UpstreamError(
            Dependency.REVIEWER,
            "the review output carried a secret it was given, so it was discarded",
        )


def _envelope(run: CompletedRun) -> _Envelope:
    if run.exit_code != 0:
        message = f"claude exited with {run.exit_code}: {_failure_detail(run)}"
        # A failure inside the run is printed as the result on stdout, not on stderr.
        if _RATE_LIMITED.search(run.stderr) or _RATE_LIMITED.search(run.stdout):
            raise RateLimitedError(Dependency.REVIEWER, f"{_RATE_LIMITED_PREFIX}; {message}")
        raise UpstreamError(Dependency.REVIEWER, message)
    try:
        envelope = _Envelope.model_validate_json(run.stdout)
    except ValidationError as error:
        raise MalformedResponseError(
            Dependency.REVIEWER, "claude printed no usable JSON envelope"
        ) from error
    if envelope.is_error:
        message = f"the review run failed ({envelope.subtype})"
        if _is_rate_limited(envelope):
            raise RateLimitedError(Dependency.REVIEWER, f"{_RATE_LIMITED_PREFIX}; {message}")
        raise UpstreamError(Dependency.REVIEWER, message)
    return envelope


def _failure_detail(run: CompletedRun) -> str:
    """Why a run exited non-zero. Claude Code prints its own errors as the JSON result on stdout,
    so stderr alone is often empty."""
    stderr = run.stderr.strip()
    try:
        envelope = _Envelope.model_validate_json(run.stdout)
    except ValidationError:
        return stderr[-_STDERR_TAIL:] or "no output"
    reason = "; ".join(envelope.errors) or envelope.result or stderr or "no details"
    detail = f"{envelope.subtype}: {reason}" if envelope.subtype else reason
    return redact_secrets(detail)[0][:_STDERR_TAIL]


def _is_rate_limited(envelope: _Envelope) -> bool:
    """Whether a failed run ended on the API's rate limit or overload."""
    if envelope.api_error_status in _RATE_LIMIT_STATUSES:
        return True
    texts = (envelope.result or "", *envelope.errors)
    return any(_RATE_LIMITED.search(text) for text in texts)


def _review(envelope: _Envelope) -> _Review:
    if envelope.result is None:
        raise MalformedResponseError(Dependency.REVIEWER, "the envelope has no result")
    try:
        outcome = _OUTCOME.validate_json(_unfenced(envelope.result))
    except ValidationError as error:
        # One bad finding rejects the lot: a partial review must not pass for a whole one.
        raise MalformedResponseError(
            Dependency.REVIEWER,
            f"the result is not a review or an error ({error.error_count()} errors)",
        ) from error
    if isinstance(outcome, _Failure):
        reason = outcome.error[:_REASON_LIMIT]
        raise UpstreamError(Dependency.REVIEWER, f"the review reported an error: {reason}")
    return outcome


def _unfenced(text: str) -> str:
    """Drop one surrounding markdown fence, which models sometimes add despite the contract."""
    stripped = text.strip()
    match = _FENCED.match(stripped)
    return match["body"] if match else stripped
