"""Reads facts about the local checkout with the git CLI.

Errors name the reviewer: the checkout is read only to guard and plan the review.
"""

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from tiered_review.adapters.process import CommandRunner, CompletedRun
from tiered_review.core.errors import Dependency, MalformedResponseError, UpstreamError

_INHERITED_VARIABLES = ("PATH", "HOME")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_STDERR_TAIL = 300
# `git merge-base --is-ancestor` answers no with this exit code; anything else above 0 fails.
_NOT_ANCESTOR = 1
# `git rev-parse --verify --quiet` exits with this when the object does not exist.
_MISSING = 1
# `git patch-id` prints nothing for an empty diff, which still needs an identity to compare.
EMPTY_PATCH_ID = "empty"


class _Git:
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
        self._environment = {n: environ[n] for n in _INHERITED_VARIABLES if n in environ}

    async def _run(
        self, workdir: Path, args: Sequence[str], *, stdin: bytes | None = None
    ) -> CompletedRun:
        return await self._runner.run(
            (self._git_bin, *args),
            cwd=workdir,
            env=self._environment,
            timeout=self._timeout,
            stdin=stdin,
        )

    async def _output(
        self, workdir: Path, args: Sequence[str], *, stdin: bytes | None = None
    ) -> str:
        """The command's stdout. Raises UpstreamError when it exits with anything but 0."""
        run = await self._run(workdir, args, stdin=stdin)
        if run.exit_code != 0:
            raise _failed(args[0], run)
        return run.stdout


class GitHead(_Git):
    """Reads the commit a checkout is at. Call it with the checkout's directory."""

    async def __call__(self, workdir: Path) -> str:
        """Raises UpstreamError when git fails, and MalformedResponseError for a non-sha."""
        head = (await self._output(workdir, ("rev-parse", "--verify", "HEAD"))).strip()
        if not _SHA.fullmatch(head):
            raise MalformedResponseError(Dependency.REVIEWER, "git rev-parse printed no commit sha")
        return head


class GitHistory(_Git):
    """Compares commits in a checkout, so a push can be reviewed incrementally."""

    async def patch_id(self, workdir: Path, base: str, head: str) -> str:
        """`git patch-id --stable` of the diff base...head, or EMPTY_PATCH_ID when it is empty.

        A rebase that leaves the diff unchanged keeps the same patch-id.
        Raises UpstreamError when git fails.
        """
        # External diff drivers and text conversions could make the same change hash differently.
        diff = await self._output(
            workdir, ("diff", "--no-ext-diff", "--no-textconv", "--no-color", f"{base}...{head}")
        )
        # The diff was decoded leniently, but the same diff always encodes to the same bytes.
        printed = await self._output(workdir, ("patch-id", "--stable"), stdin=diff.encode())
        fields = printed.split()
        return fields[0] if fields else EMPTY_PATCH_ID

    async def is_ancestor(self, workdir: Path, ancestor: str, descendant: str) -> bool:
        """True when ancestor is reachable from descendant. A commit is its own ancestor.

        A commit missing from the checkout is not an ancestor: a full clone holds every
        ancestor of its commits, and a head replaced by a force push is often not fetched.
        Raises UpstreamError when git fails for any reason but answering no.
        """
        if not await self._has_commit(workdir, ancestor):
            return False
        args = ("merge-base", "--is-ancestor", ancestor, descendant)
        run = await self._run(workdir, args)
        if run.exit_code == 0:
            return True
        if run.exit_code == _NOT_ANCESTOR:
            return False
        raise _failed(args[0], run)

    async def _has_commit(self, workdir: Path, sha: str) -> bool:
        args = ("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
        run = await self._run(workdir, args)
        if run.exit_code == 0:
            return True
        if run.exit_code == _MISSING:
            return False
        raise _failed(args[0], run)


def _failed(command: str, run: CompletedRun) -> UpstreamError:
    tail = run.stderr.strip()[-_STDERR_TAIL:] or "no stderr"
    return UpstreamError(Dependency.REVIEWER, f"git {command} exited with {run.exit_code}: {tail}")
