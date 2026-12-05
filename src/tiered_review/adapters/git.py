"""Reads facts about the local checkout with the git CLI."""

import os
import re
from collections.abc import Mapping
from pathlib import Path

from tiered_review.adapters.process import CommandRunner
from tiered_review.core.errors import Dependency, MalformedResponseError, UpstreamError

_INHERITED_VARIABLES = ("PATH", "HOME")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_STDERR_TAIL = 300


class GitHead:
    """Reads the commit a checkout is at. Call it with the checkout's directory.

    Errors name the reviewer: the checkout is checked only to guard the review.
    """

    def __init__(
        self,
        runner: CommandRunner,
        *,
        git_bin: str = "git",
        timeout_seconds: float = 30,
        environ: Mapping[str, str] = os.environ,
    ) -> None:
        self._runner = runner
        self._git_bin = git_bin
        self._timeout = timeout_seconds
        self._environ = environ

    async def __call__(self, workdir: Path) -> str:
        """Raises UpstreamError when git fails, and MalformedResponseError for a non-sha."""
        environment = {n: self._environ[n] for n in _INHERITED_VARIABLES if n in self._environ}
        run = await self._runner.run(
            (self._git_bin, "rev-parse", "--verify", "HEAD"),
            cwd=workdir,
            env=environment,
            timeout=self._timeout,
        )
        if run.exit_code != 0:
            tail = run.stderr.strip()[-_STDERR_TAIL:] or "no stderr"
            raise UpstreamError(
                Dependency.REVIEWER, f"git rev-parse exited with {run.exit_code}: {tail}"
            )
        head = run.stdout.strip()
        if not _SHA.fullmatch(head):
            raise MalformedResponseError(Dependency.REVIEWER, "git rev-parse printed no commit sha")
        return head
