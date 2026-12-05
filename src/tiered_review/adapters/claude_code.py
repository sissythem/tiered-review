"""Reviews a pull request by running Claude Code headless with the tiered-review plugin."""

import asyncio
import contextlib
import os
import re
import signal
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.models import (
    Dimension,
    Finding,
    PullRequestSnapshot,
    ReviewReport,
    ReviewRequest,
    Tier,
)

# The agent only reads: the checkout, the git history and its own environment.
ALLOWED_TOOLS = (
    "Read",
    "Grep",
    "Glob",
    "Bash(git diff *)",
    "Bash(git log *)",
    "Bash(git show *)",
    "Bash(git blame *)",
    "Bash(printenv *)",
    "Agent",
)
DISALLOWED_TOOLS = ("WebFetch", "WebSearch", "Write", "Edit")
# dontAsk denies every call no allow rule covers, as nobody is there to answer a prompt.
PERMISSION_MODE = "dontAsk"
# Only these reach the agent. GitHub tokens stay out on purpose: the agent reads untrusted
# code and text from the pull request, and anything in its environment could be exfiltrated.
_INHERITED_VARIABLES = ("PATH", "HOME", "ANTHROPIC_API_KEY")
_STDERR_TAIL = 500
_REASON_LIMIT = 300
_FENCED = re.compile(r"\A```(?:json)?[ \t]*\n(?P<body>.*)\n```\Z", re.DOTALL)


@dataclass(frozen=True)
class CompletedRun:
    exit_code: int
    stdout: str
    stderr: str


class CommandRunner(Protocol):
    # The timeout bounds the child process, so it is a parameter rather than a cancel scope.
    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float,  # noqa: ASYNC109
    ) -> CompletedRun:
        """Run argv without a shell and wait for it to exit.

        Raises UpstreamTimeoutError when it outlives the timeout, and UpstreamError when it
        cannot be started.
        """
        ...


class AsyncioCommandRunner:
    """Runs the command in its own process group, so a timeout kills its children too."""

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float,  # noqa: ASYNC109
    ) -> CompletedRun:
        with _process_errors(argv[0], timeout):
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=dict(env),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                async with asyncio.timeout(timeout):
                    stdout, stderr = await process.communicate()
            except TimeoutError:
                # The group may already be gone if it exited as the timer fired.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
                raise
        return CompletedRun(
            exit_code=process.returncode if process.returncode is not None else -1,
            stdout=stdout.decode(errors="replace"),
            stderr=stderr.decode(errors="replace"),
        )


@contextmanager
def _process_errors(program: str, timeout: float) -> Generator[None]:
    try:
        yield
    # TimeoutError is an OSError, so it must be caught first.
    except TimeoutError as error:
        raise UpstreamTimeoutError(
            Dependency.REVIEWER, f"{program} ran longer than {timeout:g}s"
        ) from error
    except OSError as error:
        raise UpstreamError(Dependency.REVIEWER, f"could not start {program}: {error}") from error


def build_argv(
    *,
    claude_bin: str,
    plugin_dir: Path,
    model: str,
    max_turns: int,
    snapshot: PullRequestSnapshot,
    tier: Tier,
) -> tuple[str, ...]:
    """The headless Claude Code command that runs the plugin's review orchestrator."""
    prompt = f"/tiered-review:review-pr {snapshot.base_sha} {snapshot.head_sha} {tier}"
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
        # Bare mode skips hooks, settings, MCP servers and CLAUDE.md from the checkout,
        # which belongs to the pull request's author.
        "--bare",
        "--no-session-persistence",
        "--plugin-dir",
        str(plugin_dir),
        "--model",
        model,
        "--max-turns",
        str(max_turns),
        "--permission-mode",
        PERMISSION_MODE,
    )


def build_environment(
    inherited: Mapping[str, str], snapshot: PullRequestSnapshot
) -> dict[str, str]:
    """A minimal environment: what the CLI needs to run, plus the pull request's text."""
    environment = {name: inherited[name] for name in _INHERITED_VARIABLES if name in inherited}
    environment["TIERED_REVIEW_PR_TITLE"] = snapshot.title
    environment["TIERED_REVIEW_PR_BODY"] = snapshot.body
    return environment


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    is_error: bool
    subtype: str = ""
    result: str | None = None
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
            snapshot=request.snapshot,
            tier=request.tier,
        )
        run = await self._runner.run(
            argv,
            cwd=self._workdir,
            env=build_environment(self._environ, request.snapshot),
            timeout=self._timeout,
        )
        envelope = _envelope(run)
        review = _review(envelope)
        return ReviewReport(findings=review.findings, model=model, cost_usd=envelope.total_cost_usd)


def _envelope(run: CompletedRun) -> _Envelope:
    if run.exit_code != 0:
        tail = run.stderr.strip()[-_STDERR_TAIL:] or "no stderr"
        raise UpstreamError(Dependency.REVIEWER, f"claude exited with {run.exit_code}: {tail}")
    try:
        envelope = _Envelope.model_validate_json(run.stdout)
    except ValidationError as error:
        raise MalformedResponseError(
            Dependency.REVIEWER, "claude printed no usable JSON envelope"
        ) from error
    if envelope.is_error:
        raise UpstreamError(Dependency.REVIEWER, f"the review run failed ({envelope.subtype})")
    return envelope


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
