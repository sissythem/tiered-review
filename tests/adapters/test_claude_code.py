import json
import sys
import time
from pathlib import Path

import pytest

from tests.builders import BASE_SHA, HEAD_SHA, finding, report, snapshot
from tests.fakes import FakeCommandRunner
from tiered_review.adapters.claude_code import (
    AsyncioCommandRunner,
    ClaudeCodeReviewer,
    CompletedRun,
    build_argv,
)
from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.models import ReviewReport, ReviewRequest, Tier

WORKDIR = Path("/checkout")
PLUGIN = Path("/plugin")
MODELS = {Tier.SIMPLE: "claude-haiku-5", Tier.COMPLEX: "claude-opus-5-5"}
TURNS = {Tier.SIMPLE: 15, Tier.COMPLEX: 60}
ENVIRON = {
    "PATH": "/usr/bin",
    "HOME": "/home/runner",
    "ANTHROPIC_API_KEY": "sk-ant-test",
    "GITHUB_TOKEN": "ghs_secret",
    "GH_TOKEN": "ghs_other",
    "AWS_SECRET_ACCESS_KEY": "aws",
}
FINDING_JSON = finding().model_dump(mode="json")


def envelope(result: object, *, is_error: bool = False, cost: float = 0.42) -> str:
    text = result if isinstance(result, str) else json.dumps(result)
    return json.dumps(
        {
            "type": "result",
            "subtype": "error_max_turns" if is_error else "success",
            "is_error": is_error,
            "result": text,
            "num_turns": 9,
            "total_cost_usd": cost,
        }
    )


def completed(stdout: str, *, exit_code: int = 0, stderr: str = "") -> CompletedRun:
    return CompletedRun(exit_code=exit_code, stdout=stdout, stderr=stderr)


def reviewer(runner: FakeCommandRunner) -> ClaudeCodeReviewer:
    return ClaudeCodeReviewer(
        runner,
        workdir=WORKDIR,
        plugin_dir=PLUGIN,
        models=MODELS,
        max_turns=TURNS,
        timeout_seconds=900,
        environ=ENVIRON,
    )


def request(tier: Tier = Tier.COMPLEX) -> ReviewRequest:
    return ReviewRequest(snapshot=snapshot(), tier=tier)


async def outcome(run: CompletedRun) -> ReviewReport:
    return await reviewer(FakeCommandRunner(run)).review(request())


class TestCommand:
    @pytest.mark.parametrize("tier", list(Tier))
    def test_runs_the_orchestrator_with_the_tiers_model_and_turn_cap(self, tier: Tier) -> None:
        argv = build_argv(
            claude_bin="claude",
            plugin_dir=PLUGIN,
            model=MODELS[tier],
            max_turns=TURNS[tier],
            snapshot=snapshot(),
            tier=tier,
        )

        assert argv == (
            "claude",
            "-p",
            f"/tiered-review:review-pr {BASE_SHA} {HEAD_SHA} {tier}",
            "--allowedTools",
            "Read",
            "Grep",
            "Glob",
            "Bash(git diff *)",
            "Bash(git log *)",
            "Bash(git show *)",
            "Bash(git blame *)",
            "Bash(printenv *)",
            "Agent",
            "--disallowedTools",
            "WebFetch",
            "WebSearch",
            "Write",
            "Edit",
            "--output-format",
            "json",
            "--bare",
            "--no-session-persistence",
            "--plugin-dir",
            "/plugin",
            "--model",
            MODELS[tier],
            "--max-turns",
            str(TURNS[tier]),
            "--permission-mode",
            "dontAsk",
        )

    async def test_runs_in_the_checkout_with_the_timeout(self) -> None:
        runner = FakeCommandRunner(completed(envelope({"findings": [], "dimensions": []})))

        await reviewer(runner).review(request(Tier.SIMPLE))

        [run] = runner.runs
        assert run.cwd == WORKDIR
        assert run.timeout == 900
        assert "claude-haiku-5" in run.argv

    async def test_passes_only_a_minimal_environment_without_github_tokens(self) -> None:
        runner = FakeCommandRunner(completed(envelope({"findings": [], "dimensions": []})))

        await reviewer(runner).review(request())

        assert runner.runs[0].env == {
            "PATH": "/usr/bin",
            "HOME": "/home/runner",
            "ANTHROPIC_API_KEY": "sk-ant-test",
            "TIERED_REVIEW_PR_TITLE": "Fix the widget count",
            "TIERED_REVIEW_PR_BODY": "",
        }

    def test_refuses_a_tier_without_a_model(self) -> None:
        with pytest.raises(ValueError, match="models"):
            ClaudeCodeReviewer(
                FakeCommandRunner(completed("")),
                workdir=WORKDIR,
                plugin_dir=PLUGIN,
                models={Tier.SIMPLE: "claude-haiku-5"},
                max_turns=TURNS,
                timeout_seconds=1,
            )


class TestResult:
    @pytest.mark.parametrize(
        "result",
        [
            json.dumps({"findings": [FINDING_JSON], "dimensions": ["correctness"]}),
            "```json\n" + json.dumps({"findings": [FINDING_JSON], "dimensions": []}) + "\n```",
            "```\n" + json.dumps({"findings": [FINDING_JSON], "dimensions": []}) + "\n```\n",
        ],
        ids=["plain", "json-fence", "bare-fence"],
    )
    async def test_returns_the_findings_with_the_model_and_cost(self, result: str) -> None:
        reviewed = await outcome(completed(envelope(result)))

        assert reviewed == report(finding()).model_copy(
            update={"model": "claude-opus-5-5", "cost_usd": 0.42}
        )

    async def test_an_error_object_raises_with_its_reason(self) -> None:
        with pytest.raises(UpstreamError, match="diff too large") as caught:
            await outcome(completed(envelope({"error": "diff too large"})))

        assert type(caught.value) is UpstreamError
        assert caught.value.dependency is Dependency.REVIEWER

    @pytest.mark.parametrize(
        "result",
        [
            json.dumps({"findings": [FINDING_JSON, {**FINDING_JSON, "start_line": 0}]}),
            json.dumps({"findings": [{**FINDING_JSON, "dimension": "vibes"}], "dimensions": []}),
            json.dumps({"findings": [], "dimensions": [], "verdict": "approve"}),
            "Here is my review:\n```json\n{}\n```",
            "```json\n```json\n{}\n```\n```",
            "no JSON at all",
        ],
        ids=[
            "invalid-finding",
            "unknown-dimension",
            "extra-key",
            "prose",
            "double-fence",
            "text",
        ],
    )
    async def test_anything_else_is_malformed(self, result: str) -> None:
        with pytest.raises(MalformedResponseError):
            await outcome(completed(envelope(result)))


class TestRunFailures:
    async def test_a_non_zero_exit_raises_with_the_stderr_tail(self) -> None:
        stderr = "x" * 1000 + "API key rejected"

        with pytest.raises(UpstreamError, match=r"exited with 1: x+API key rejected$") as caught:
            await outcome(completed("", exit_code=1, stderr=stderr))

        assert len(str(caught.value)) < 600

    async def test_an_error_envelope_raises(self) -> None:
        with pytest.raises(UpstreamError, match="error_max_turns") as caught:
            await outcome(completed(envelope("", is_error=True)))

        assert type(caught.value) is UpstreamError

    @pytest.mark.parametrize(
        "stdout",
        [
            "not json",
            json.dumps({"is_error": False, "result": "{}"}),
            json.dumps({"is_error": False, "total_cost_usd": 0}),
        ],
        ids=["not-json", "no-cost", "no-result"],
    )
    async def test_an_unusable_envelope_is_malformed(self, stdout: str) -> None:
        with pytest.raises(MalformedResponseError):
            await outcome(completed(stdout))

    async def test_a_timeout_propagates(self) -> None:
        timeout = UpstreamTimeoutError(Dependency.REVIEWER, "claude ran longer than 900s")
        runner = FakeCommandRunner(completed(""), error=timeout)

        with pytest.raises(UpstreamTimeoutError):
            await reviewer(runner).review(request())


class TestAsyncioCommandRunner:
    async def test_captures_the_exit_code_output_and_environment(self, tmp_path: Path) -> None:
        script = (
            "import os, sys; print(os.environ['ONLY']); print('oops', file=sys.stderr); sys.exit(3)"
        )

        run = await AsyncioCommandRunner().run(
            [sys.executable, "-c", script], cwd=tmp_path, env={"ONLY": "this"}, timeout=10
        )

        assert run.exit_code == 3
        assert run == CompletedRun(exit_code=3, stdout="this\n", stderr="oops\n")

    async def test_kills_the_process_when_it_overruns(self, tmp_path: Path) -> None:
        started = time.monotonic()

        with pytest.raises(UpstreamTimeoutError, match=r"longer than 0\.2s"):
            await AsyncioCommandRunner().run(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=tmp_path,
                env={},
                timeout=0.2,
            )

        assert time.monotonic() - started < 5

    async def test_a_missing_program_raises(self, tmp_path: Path) -> None:
        with pytest.raises(UpstreamError, match="could not start"):
            await AsyncioCommandRunner().run(
                [str(tmp_path / "no-such-claude")], cwd=tmp_path, env={}, timeout=1
            )
