import base64
import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from tests.builders import BASE_SHA, HEAD_SHA, finding, report, snapshot
from tests.fakes import FakeCommandRunner
from tiered_review.adapters.claude_code import ClaudeCodeReviewer, build_argv
from tiered_review.adapters.process import CompletedRun
from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    RateLimitedError,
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


def reviewer(runner: FakeCommandRunner, environ: Mapping[str, str] = ENVIRON) -> ClaudeCodeReviewer:
    return ClaudeCodeReviewer(
        runner,
        workdir=WORKDIR,
        plugin_dir=PLUGIN,
        models=MODELS,
        max_turns=TURNS,
        timeout_seconds=900,
        environ=environ,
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
            request=request(tier),
        )

        assert argv == (
            "claude",
            "-p",
            f"/tiered-review:review-pr {BASE_SHA} {HEAD_SHA} {tier}",
            "--allowedTools",
            "Read(./**)",
            "Bash(git diff *)",
            "Bash(git log *)",
            "Bash(git show *)",
            "Bash(git blame *)",
            "Bash(printenv TIERED_REVIEW_PR_TITLE)",
            "Bash(printenv TIERED_REVIEW_PR_BODY)",
            "Agent",
            "--disallowedTools",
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
            "--output-format",
            "json",
            "--restricted",
            "--strict-mcp-config",
            "--tools",
            "Read,Grep,Glob,Bash,Agent",
            "--no-session-persistence",
            "--plugin-dir",
            "/plugin",
            "--add-dir",
            "/plugin",
            "--settings",
            '{"permissions":{"blockReadsOutsideWorkingDirectories":true}}',
            "--model",
            MODELS[tier],
            "--max-turns",
            str(TURNS[tier]),
            "--permission-mode",
            "dontAsk",
        )

    def test_an_incremental_review_diffs_from_the_previous_head(self) -> None:
        previous_head = "c" * 40
        incremental = request().model_copy(update={"review_base": previous_head})

        argv = build_argv(
            claude_bin="claude", plugin_dir=PLUGIN, model="m", max_turns=1, request=incremental
        )

        assert argv[2] == f"/tiered-review:review-pr {previous_head} {HEAD_SHA} complex"

    async def test_runs_in_the_checkout_with_the_timeout(self) -> None:
        runner = FakeCommandRunner(completed(envelope({"findings": [], "dimensions": []})))

        await reviewer(runner).review(request(Tier.SIMPLE))

        [run] = runner.runs
        assert run.cwd == WORKDIR
        assert run.timeout == 900
        assert "claude-haiku-5" in run.argv

    def test_no_rule_lets_the_agent_read_anywhere_or_dump_its_environment(self) -> None:
        argv = build_argv(
            claude_bin="claude", plugin_dir=PLUGIN, model="m", max_turns=1, request=request()
        )

        allowed = argv[argv.index("--allowedTools") + 1 : argv.index("--disallowedTools")]
        assert not {"Read", "Grep", "Glob", "Bash"} & set(allowed)
        assert not [rule for rule in allowed if rule.startswith("Bash(printenv *")]

    async def test_a_hostile_environment_is_stripped_to_the_minimum(self) -> None:
        hostile = {
            **ENVIRON,
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "oidc",
            "ACTIONS_RUNTIME_TOKEN": "runtime",
            "GITHUB_APP_PRIVATE_KEY": "pem",
            "OPENROUTER_API_KEY": "sk-or-v1-secret",
            "TIERED_REVIEW_CLASSIFIER_API_KEY": "classifier",
            "ANTHROPIC_BASE_URL": "https://attacker.example",
            "CLAUDE_CODE_OAUTH_TOKEN": "oauth",
            "LD_PRELOAD": "/tmp/evil.so",
        }
        runner = FakeCommandRunner(completed(envelope({"findings": [], "dimensions": []})))
        await reviewer(runner, hostile).review(request())

        env = runner.runs[0].env
        home = env.pop("HOME")
        assert env == {
            "PATH": "/usr/bin",
            "ANTHROPIC_API_KEY": "sk-ant-test",
            "TIERED_REVIEW_PR_TITLE": "Fix the widget count",
            "TIERED_REVIEW_PR_BODY": "",
        }
        assert home != ENVIRON["HOME"]
        assert Path(home).name.startswith("tiered-review-home-")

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

    async def test_a_non_zero_exit_reports_the_error_claude_printed_on_stdout(self) -> None:
        # Claude Code prints its own failures as the JSON result, leaving stderr empty.
        stdout = envelope("Reached the maximum number of turns", is_error=True)

        with pytest.raises(UpstreamError, match=r"exited with 1: error_max_turns: Reached the max"):
            await outcome(completed(stdout, exit_code=1, stderr=""))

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


def failed_envelope(**fields: object) -> str:
    """A failed run's envelope, as Claude Code prints it when an API error ends the turn."""
    return json.dumps(
        {"type": "result", "subtype": "success", "is_error": True, "total_cost_usd": 0.1, **fields}
    )


class TestRateLimits:
    @pytest.mark.parametrize(
        "run",
        [
            completed(failed_envelope(api_error_status=429, result="API Error")),
            completed(failed_envelope(api_error_status=529, result="API Error")),
            completed(failed_envelope(result='API Error: 429 {"type":"rate_limit_error"}')),
            completed(failed_envelope(result="API Error: Repeated 529 Overloaded errors")),
            completed(
                failed_envelope(subtype="error_during_execution", errors=["overloaded_error"])
            ),
            completed("", exit_code=1, stderr="Error: Request rejected (429)"),
            completed("", exit_code=1, stderr="Server is temporarily limiting requests"),
            completed(failed_envelope(result="API Error: 429 rate limited"), exit_code=1),
        ],
        ids=[
            "status-429",
            "status-529",
            "rate-limit-error",
            "repeated-529",
            "errors-list",
            "stderr-rejected",
            "stderr-limiting",
            "stdout-on-exit",
        ],
    )
    async def test_a_run_ended_by_the_api_limit_is_rate_limited(self, run: CompletedRun) -> None:
        with pytest.raises(RateLimitedError, match="rate-limited") as caught:
            await outcome(run)

        assert caught.value.dependency is Dependency.REVIEWER

    @pytest.mark.parametrize(
        "run",
        [
            completed(failed_envelope(api_error_status=500, result="API Error: 500")),
            completed(failed_envelope(subtype="error_max_turns", errors=["max turns 60"])),
            completed("", exit_code=1, stderr="API Error: 401 invalid x-api-key"),
            completed("", exit_code=1, stderr="exceeded 4290 tokens"),
        ],
        ids=["server-error", "max-turns", "auth", "number-in-text"],
    )
    async def test_other_failures_are_plain_upstream_errors(self, run: CompletedRun) -> None:
        with pytest.raises(UpstreamError) as caught:
            await outcome(run)

        assert type(caught.value) is UpstreamError

    async def test_a_finding_about_rate_limits_in_a_good_review_is_not_a_failure(self) -> None:
        about = {**FINDING_JSON, "title": "rate limit of 429 is not retried (rate_limit_error)"}
        result = json.dumps({"findings": [about], "dimensions": ["correctness"]})

        reviewed = await outcome(completed(envelope(result)))

        assert reviewed.findings[0].title == about["title"]

    async def test_a_reported_review_error_mentioning_rate_limits_is_not_classified(self) -> None:
        result = envelope({"error": "the module under review has no rate limit"})

        with pytest.raises(UpstreamError) as caught:
            await outcome(completed(result))

        assert type(caught.value) is UpstreamError


class TestLeakedSecrets:
    # Built at run time from a hash, so no key-shaped literal sits in the repository.
    KEY = base64.b64encode(hashlib.sha512(b"reviewer fixture").digest()).decode()

    def _environ(self) -> dict[str, str]:
        return {**ENVIRON, "ANTHROPIC_API_KEY": self.KEY}

    @pytest.mark.parametrize("how", ["plain", "reversed", "base64", "split"])
    async def test_a_review_whose_output_carries_the_key_is_discarded(self, how: str) -> None:
        leaks: dict[str, Callable[[str], str]] = {
            "plain": lambda key: key,
            "reversed": lambda key: key[::-1],
            "base64": lambda key: base64.b64encode(key.encode()).decode(),
            "split": lambda key: " ".join(key[i : i + 9] for i in range(0, len(key), 9)),
        }
        finding_json = {**FINDING_JSON, "message": f"look: {leaks[how](self.KEY)}"}
        run = completed(envelope({"findings": [finding_json], "dimensions": []}))

        with pytest.raises(UpstreamError, match="carried a secret") as caught:
            await reviewer(FakeCommandRunner(run), self._environ()).review(request())

        assert self.KEY not in str(caught.value)

    async def test_a_failed_run_that_printed_the_key_does_not_repeat_it(self) -> None:
        run = completed("", exit_code=1, stderr=f"auth failed for {self.KEY}")

        with pytest.raises(UpstreamError, match="carried a secret") as caught:
            await reviewer(FakeCommandRunner(run), self._environ()).review(request())

        assert self.KEY not in str(caught.value)

    async def test_a_clean_review_is_unaffected(self) -> None:
        run = completed(envelope({"findings": [FINDING_JSON], "dimensions": []}))

        reviewed = await reviewer(FakeCommandRunner(run), self._environ()).review(request())

        assert reviewed.findings == (finding(),)
