import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.builders import BASE_SHA, HEAD_SHA
from tests.fakes import FakeCommandRunner
from tiered_review.adapters.claude_code import AsyncioCommandRunner, CompletedRun
from tiered_review.adapters.secrets import GitleaksScanner, remove_sensitive_files
from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.models import SecretLeak, SecretScanResult

WORKDIR = Path("/checkout")
ENVIRON = {"PATH": "/usr/bin", "HOME": "/home/runner", "GITHUB_TOKEN": "ghs_secret"}


def gitleaks_finding(path: str, line: int, rule: str) -> dict[str, object]:
    return {
        "RuleID": rule,
        "StartLine": line,
        "File": path,
        "Secret": "REDACTED",
        "Match": "REDACTED",
        "Commit": HEAD_SHA,
        "Fingerprint": f"{HEAD_SHA}:{path}:{rule}:{line}",
    }


def completed(stdout: str, *, exit_code: int = 0, stderr: str = "") -> CompletedRun:
    return CompletedRun(exit_code=exit_code, stdout=stdout, stderr=stderr)


async def scan(runner: FakeCommandRunner) -> SecretScanResult:
    scanner = GitleaksScanner(runner, timeout_seconds=30, environ=ENVIRON)
    return await scanner.scan(WORKDIR, BASE_SHA, HEAD_SHA)


class TestCommand:
    async def test_scans_only_the_pull_requests_commits_through_the_git_directory(self) -> None:
        runner = FakeCommandRunner(completed("[]"))

        await scan(runner)

        [run] = runner.runs
        assert run.argv[:3] == ("gitleaks", "git", "/checkout/.git")
        assert f"--log-opts={BASE_SHA}..{HEAD_SHA}" in run.argv
        assert {"--redact", "--ignore-gitleaks-allow"} <= set(run.argv)
        assert (run.cwd, run.timeout) == (WORKDIR, 30)

    async def test_forces_the_default_rules_and_passes_no_credentials(self) -> None:
        runner = FakeCommandRunner(completed("[]"))

        await scan(runner)

        [run] = runner.runs
        assert run.env == {
            "PATH": "/usr/bin",
            "HOME": "/home/runner",
            "GITLEAKS_CONFIG_TOML": "[extend]\nuseDefault = true\n",
        }

    @pytest.mark.parametrize(
        ("base", "head"),
        [
            pytest.param("main --output=/tmp/x", HEAD_SHA, id="option-in-base"),
            pytest.param(BASE_SHA, "HEAD", id="symbolic-head"),
        ],
    )
    async def test_refuses_anything_but_commit_shas(self, base: str, head: str) -> None:
        runner = FakeCommandRunner(completed("[]"))

        with pytest.raises(ValueError, match="not a commit sha"):
            await GitleaksScanner(runner).scan(WORKDIR, base, head)

        assert runner.runs == []


class TestReport:
    async def test_an_empty_report_means_no_leaks(self) -> None:
        assert await scan(FakeCommandRunner(completed("[]"))) == SecretScanResult(leaks=())

    async def test_reports_where_each_leak_is_and_which_rule_caught_it(self) -> None:
        report = [
            gitleaks_finding("config/settings.py", 12, "aws-access-token"),
            gitleaks_finding("deploy.sh", 3, "generic-api-key"),
        ]

        result = await scan(FakeCommandRunner(completed(json.dumps(report))))

        assert result.leaks == (
            SecretLeak(path="config/settings.py", line=12, rule="aws-access-token"),
            SecretLeak(path="deploy.sh", line=3, rule="generic-api-key"),
        )


class TestFailures:
    @pytest.mark.parametrize(
        ("run", "message"),
        [
            pytest.param(
                completed("", exit_code=126, stderr="permission denied"),
                r"exit 126\): permission denied",
                id="non-zero-exit",
            ),
            pytest.param(
                completed("[]", stderr="ERR fatal: bad revision"),
                "fatal: bad revision",
                id="error-logged-with-an-empty-report",
            ),
            pytest.param(completed("", exit_code=1), "no stderr", id="silent-failure"),
        ],
    )
    async def test_a_failed_scan_is_an_error_not_a_clean_result(
        self, run: CompletedRun, message: str
    ) -> None:
        with pytest.raises(UpstreamError, match=message) as caught:
            await scan(FakeCommandRunner(run))

        assert caught.value.dependency is Dependency.SECRET_SCANNER

    @pytest.mark.parametrize(
        "stdout",
        [
            pytest.param("not json AKIA-looking-secret", id="not-json"),
            pytest.param('{"File": "a.py"}', id="not-a-list"),
            pytest.param(json.dumps([{"File": "a.py", "RuleID": "x"}]), id="missing-line"),
            pytest.param(json.dumps([gitleaks_finding("a.py", 0, "x")]), id="line-zero"),
        ],
    )
    async def test_unusable_output_is_malformed_and_never_quoted(self, stdout: str) -> None:
        with pytest.raises(MalformedResponseError) as caught:
            await scan(FakeCommandRunner(completed(stdout)))

        assert caught.value.dependency is Dependency.SECRET_SCANNER
        assert "AKIA" not in str(caught.value)

    @pytest.mark.parametrize(
        ("raised", "expected"),
        [
            pytest.param(
                UpstreamTimeoutError(Dependency.REVIEWER, "gitleaks ran longer than 30s"),
                UpstreamTimeoutError,
                id="timeout",
            ),
            pytest.param(
                UpstreamError(Dependency.REVIEWER, "could not start gitleaks: not found"),
                UpstreamError,
                id="missing-binary",
            ),
        ],
    )
    async def test_runner_failures_are_attributed_to_the_scanner(
        self, raised: UpstreamError, expected: type[UpstreamError]
    ) -> None:
        runner = FakeCommandRunner(completed("[]"), error=raised)

        with pytest.raises(expected) as caught:
            await scan(runner)

        assert type(caught.value) is expected
        assert str(caught.value) == f"secret_scanner: {str(raised).removeprefix('reviewer: ')}"


def touch(root: Path, *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("x")


class TestRemoveSensitiveFiles:
    def test_removes_matching_files_at_any_depth_and_keeps_the_rest(self, tmp_path: Path) -> None:
        touch(
            tmp_path,
            ".env",
            ".env.production",
            ".env.example",
            "app/certs/server.pem",
            "app/settings.py",
            "deploy/id_rsa.pub",
            "deploy/credentials-prod.json",
            "ui/.NPMRC",
            "README.md",
        )

        removed = remove_sensitive_files(tmp_path)

        assert removed == (
            ".env",
            ".env.production",
            "app/certs/server.pem",
            "deploy/credentials-prod.json",
            "deploy/id_rsa.pub",
            "ui/.NPMRC",
        )
        remaining = sorted(
            p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
        )
        assert remaining == [".env.example", "README.md", "app/settings.py"]

    def test_uses_the_given_patterns_instead_of_the_defaults(self, tmp_path: Path) -> None:
        touch(tmp_path, ".env", "secrets.yaml", "public.yaml")

        assert remove_sensitive_files(tmp_path, ["*.yaml", "!public.yaml"]) == ("secrets.yaml",)
        assert (tmp_path / ".env").exists()

    def test_leaves_the_git_directory_alone(self, tmp_path: Path) -> None:
        touch(tmp_path, ".git/hooks/deploy.key")

        assert remove_sensitive_files(tmp_path) == ()
        assert (tmp_path / ".git/hooks/deploy.key").exists()

    def test_removes_a_sensitive_link_but_never_its_target_outside(self, tmp_path: Path) -> None:
        outside, checkout = tmp_path / "outside", tmp_path / "checkout"
        touch(outside, "real.pem", "nested/.env")
        checkout.mkdir()
        (checkout / "linked.pem").symlink_to(outside / "real.pem")
        (checkout / "linked-dir").symlink_to(outside / "nested", target_is_directory=True)

        removed = remove_sensitive_files(checkout)

        assert removed == ("linked.pem",)
        assert not (checkout / "linked.pem").is_symlink()
        assert (outside / "real.pem").exists()
        assert (outside / "nested/.env").exists()


GITLEAKS = shutil.which("gitleaks")


def git(repo: Path, *args: str) -> str:
    environment = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com"}
    environment |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    done = subprocess.run(
        ["git", *args], cwd=repo, env=environment, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


@pytest.mark.integration
@pytest.mark.skipif(GITLEAKS is None, reason="gitleaks is not on PATH")
async def test_gitleaks_finds_a_committed_key_that_the_pull_request_tries_to_hide(
    tmp_path: Path,
) -> None:
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    # Assembled at run time so this file does not trip the repository's own secret scan.
    key = "AKIA" + "QYLPMN5HHHFPZAM2"
    (tmp_path / "settings.py").write_text(f'AWS_ACCESS_KEY_ID = "{key}"\n')
    (tmp_path / ".gitleaks.toml").write_text('[allowlist]\npaths = ["settings.py"]\n')
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "--quiet", "-m", "add settings")
    head = git(tmp_path, "rev-parse", "HEAD")

    scanner = GitleaksScanner(AsyncioCommandRunner(), timeout_seconds=60)
    result = await scanner.scan(tmp_path, base, head)

    assert result.leaks == (SecretLeak(path="settings.py", line=1, rule="aws-access-token"),)
