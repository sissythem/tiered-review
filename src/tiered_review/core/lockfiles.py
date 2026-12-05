"""Turns lockfile diffs into a list of package version changes.

A raw lockfile diff is long, noisy and mostly hashes. Shown as-is, it makes a routine patch
bump look as alarming as a rewrite; hidden, it lets a major upgrade slip past. The classifier
gets this summary instead.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from enum import StrEnum
from pathlib import PurePosixPath

from tiered_review.core.models import ChangedFile, Schema


class Side(StrEnum):
    BEFORE = "before"
    AFTER = "after"


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    MAJOR = "major"
    MINOR = "minor"
    PATCH = "patch"
    DOWNGRADE = "downgrade"
    OTHER = "other"


class PackageChange(Schema):
    name: str
    before: str | None
    after: str | None
    kind: ChangeKind


class LockfileSummary(Schema):
    path: str
    changes: tuple[PackageChange, ...]
    diff_available: bool


type Version = tuple[str, Side, str]
type Parser = Callable[[Iterable[str]], Iterator[Version]]

_SIGNS = {"-": Side.BEFORE, "+": Side.AFTER}


def _name_then_version(name: str, version: str) -> Parser:
    """For formats where a line naming the package comes shortly before its version line.

    The name line is usually unchanged context, so it is read from any line, while versions
    are read only from added and removed lines. A hunk header resets the name, because a
    version line whose package is not in view cannot be attributed.
    """
    name_pattern, version_pattern = re.compile(name), re.compile(version)

    def parse(lines: Iterable[str]) -> Iterator[Version]:
        current: str | None = None
        for line in lines:
            if line.startswith("@@"):
                current = None
            elif match := name_pattern.match(line[1:]):
                current = match[1]
            elif (
                (side := _SIGNS.get(line[:1]))
                and current
                and (match := version_pattern.match(line[1:]))
            ):
                yield current, side, match[1]

    return parse


# uv.lock, poetry.lock, Cargo.lock: `name = "x"` sits right above `version = "1.2.3"`.
_toml_packages = _name_then_version(r'name = "([^"]+)"', r'version = "([^"]+)"')
# package-lock.json v2/v3: a `"node_modules/x": {` key, then its `"version"`.
_npm_packages = _name_then_version(
    r'\s*"(?:[^"]*/)?node_modules/((?:@[^/"]+/)?[^/"]+)": \{', r'\s*"version": "([^"]+)"'
)
# yarn.lock: an unindented `x@^1.0.0:` header, then an indented `version`.
_yarn_packages = _name_then_version(r'"?(@?[^@"\s]+)@', r'\s+version:? "?([^"\s]+)"?')


def _pnpm_packages(lines: Iterable[str]) -> Iterator[Version]:
    """pnpm-lock.yaml: the version is part of each package key, e.g. `/x@1.2.3:`."""
    for line in lines:
        if (side := _SIGNS.get(line[:1])) and (
            match := re.match(r"\s+'?/?((?:@[^@/\s']+/)?[^@/\s']+)@(\d[^:(\s']*)", line[1:])
        ):
            yield match[1], side, match[2]


def _go_modules(lines: Iterable[str]) -> Iterator[Version]:
    """go.sum: `module version[/go.mod] h1:hash` on every line."""
    for line in lines:
        if (side := _SIGNS.get(line[:1])) and (
            match := re.match(r"(\S+) (v[^\s/]+)(?:/go\.mod)? h1:", line[1:])
        ):
            yield match[1], side, match[2]


PARSERS: Mapping[str, Parser] = {
    "Cargo.lock": _toml_packages,
    "go.sum": _go_modules,
    "package-lock.json": _npm_packages,
    "pnpm-lock.yaml": _pnpm_packages,
    "poetry.lock": _toml_packages,
    "uv.lock": _toml_packages,
    "yarn.lock": _yarn_packages,
}


def is_lockfile(path: str) -> bool:
    return PurePosixPath(path).name in PARSERS


def summarise(file: ChangedFile) -> LockfileSummary:
    """Summarise one lockfile. Raises KeyError for a file `is_lockfile` rejects."""
    parser = PARSERS[PurePosixPath(file.path).name]
    if file.patch is None:
        return LockfileSummary(path=file.path, changes=(), diff_available=False)
    versions: defaultdict[str, dict[Side, set[str]]] = defaultdict(
        lambda: {Side.BEFORE: set[str](), Side.AFTER: set[str]()}
    )
    for name, side, version in parser(file.patch.splitlines()):
        versions[name][side].add(version)
    changes = (
        _change(name, sides[Side.BEFORE], sides[Side.AFTER])
        for name, sides in sorted(versions.items())
        if sides[Side.BEFORE] != sides[Side.AFTER]
    )
    return LockfileSummary(path=file.path, changes=tuple(changes), diff_available=True)


def _change(name: str, before: set[str], after: set[str]) -> PackageChange:
    old = ", ".join(sorted(before)) or None
    new = ", ".join(sorted(after)) or None
    return PackageChange(name=name, before=old, after=new, kind=classify(old, new))


_SEMVER = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def classify(before: str | None, after: str | None) -> ChangeKind:
    if before is None:
        return ChangeKind.ADDED
    if after is None:
        return ChangeKind.REMOVED
    old, new = _SEMVER.fullmatch(before), _SEMVER.fullmatch(after)
    if old is None or new is None:
        return ChangeKind.OTHER
    return _bump(
        tuple(int(part) for part in old.groups()), tuple(int(part) for part in new.groups())
    )


def _bump(old: tuple[int, ...], new: tuple[int, ...]) -> ChangeKind:
    if new < old:
        return ChangeKind.DOWNGRADE
    if new[0] != old[0]:
        return ChangeKind.MAJOR
    if new[1] != old[1]:
        return ChangeKind.MINOR
    return ChangeKind.PATCH
