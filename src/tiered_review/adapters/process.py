"""Runs an external command line tool as a child process, for the adapters that wrap one."""

import asyncio
import contextlib
import os
import signal
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from tiered_review.core.errors import Dependency, UpstreamError, UpstreamTimeoutError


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
        stdin: bytes | None = None,
    ) -> CompletedRun:
        """Run argv without a shell, feed it stdin when given, and wait for it to exit.

        Raises UpstreamTimeoutError when it outlives the timeout, and UpstreamError when it
        cannot be started.
        """
        ...


class AsyncioCommandRunner:
    """Runs the command in its own process group, so a timeout kills its children too."""

    def __init__(self, *, dependency: Dependency) -> None:
        """Blame `dependency`, the tool this runner starts, when the command fails."""
        self._dependency = dependency

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float,  # noqa: ASYNC109
        stdin: bytes | None = None,
    ) -> CompletedRun:
        with _process_errors(self._dependency, argv[0], timeout):
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=dict(env),
                stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                async with asyncio.timeout(timeout):
                    stdout, stderr = await process.communicate(stdin)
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
def _process_errors(dependency: Dependency, program: str, timeout: float) -> Generator[None]:
    try:
        yield
    # TimeoutError is an OSError, so it must be caught first.
    except TimeoutError as error:
        raise UpstreamTimeoutError(dependency, f"{program} ran longer than {timeout:g}s") from error
    except OSError as error:
        raise UpstreamError(dependency, f"could not start {program}: {error}") from error
