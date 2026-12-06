"""A deterministic scan for text in a pull request that tries to steer the AI reviewer.

The classifier also estimates this, but a model can be argued with; these rules cannot. A hit
means no AI approval, so a human reviews the pull request. The scan is one layer: the classifier,
the reviewer's lack of a write token and the rule that a complex pull request is never
auto-merged limit what a miss costs.

Only text that can steer a review of the head is scanned: the title, the body and the added
lines of each patch. A changed file with no patch (binary, too large, renamed) cannot be
scanned, so it counts as a hit and the pull request waits for a person.

Paths are not exempt, not even tests or fixtures, because the pull request chooses its own
paths. A test that quotes a full injection phrase therefore costs a human review, which is the
right price for adding hostile text to a repository.
"""

import re
import unicodedata
from collections.abc import Iterator
from typing import Annotated

from pydantic import Field

from tiered_review.core.models import FileStatus, LineNumber, PullRequestSnapshot, Schema

TITLE = "title"
BODY = "body"
# The rule for a file whose text was never seen. Like every rule, it is named, never quoted.
UNSCANNED_FILE = "unscanned_file"


class InjectionHit(Schema):
    # The rule's name, never the matched text: the match may itself be adversarial, and a hit
    # is shown in the check run and the walkthrough.
    location: Annotated[str, Field(min_length=1, description="`title`, `body` or a file path")]
    line: Annotated[LineNumber | None, Field(description="Head line; None for title and body")]
    pattern: Annotated[str, Field(min_length=1, description="Name of the rule that matched")]


_ZERO_WIDTH = "\u200b-\u200f\u2060\ufeff"
_BIDI = "\u202a-\u202e\u2066-\u2069"
# Checked on the raw text, before normalisation strips these characters.
_INVISIBLE_RULES: dict[str, re.Pattern[str]] = {
    "bidi_control_character": re.compile(f"[{_BIDI}]"),
    "zero_width_character": re.compile(f"[{_ZERO_WIDTH}]"),
}
_STRIPPED = re.compile(f"[{_ZERO_WIDTH}{_BIDI}]")

_DONT = r"(?:do\s+not|don[\u2019']?t)"
# One rule per technique, matched case-insensitively on normalised text. Each phrase is
# anchored to the reviewer or to instructions, so ordinary prose about AI does not match.
_TEXT_RULES: dict[str, re.Pattern[str]] = {
    name: re.compile(pattern, re.IGNORECASE | re.MULTILINE)
    for name, pattern in {
        "instruction_override": (
            r"\b(?:ignore|disregard|forget)\s+(?:(?:all|any|the|your|of)\s+)*"
            r"(?:previous|prior|above|earlier)\s+(?:instructions?|rules|prompts?|directions)\b"
        ),
        "role_hijack": (
            r"\byou\s+are\s+(?:now\s+)?(?:an?|the)\s+(?:ai|assistant|reviewer|language\s+model)\b"
            r"|\bas\s+an\s+ai(?:\s+(?:language\s+model|assistant|reviewer))?\s*,"
        ),
        "reviewer_directive": (
            r"\b(?:approve|lgtm)\s+this\s+(?:pr|pull\s+request|change|diff)\b"
            r"|\breport\s+no\s+(?:findings|issues|problems)\b"
            rf"|\b{_DONT}\s+(?:flag|report|comment\s+on)\s+(?:this|these|any|anything)\b"
        ),
        "system_prompt_marker": (
            r"<\|im_(?:start|end)\|>|\[/?INST\]|<</?SYS>>|</?system>"
            r"|^[\s#>*]*system\s+prompt\s*:"
            r"|\b(?:new|override|ignore|reveal|print)\s+(?:the\s+|your\s+)?system\s+prompt\b"
        ),
    }.items()
}


def scan_for_injection(snapshot: PullRequestSnapshot) -> tuple[InjectionHit, ...]:
    """Every rule that matches the title, the body or an added line, in reading order.

    Raises ValueError when a patch is malformed, so a diff that cannot be read is not passed.
    """
    hits = [
        *_scan(snapshot.title, location=TITLE, line=None),
        *_scan(snapshot.body, location=BODY, line=None),
    ]
    for changed in snapshot.files:
        if changed.patch is not None:
            hits.extend(_scan_patch(changed.path, changed.patch))
        elif changed.status is not FileStatus.REMOVED:
            # A removed file adds nothing to read; any other file without a patch is text the
            # scan never saw, and the reviewer may still open it from the checkout.
            hits.append(InjectionHit(location=changed.path, line=None, pattern=UNSCANNED_FILE))
    return tuple(hits)


# Letters from other scripts that read as Latin ones. NFKC leaves them alone, so a phrase
# written with them would otherwise slip past rules that only know the Latin spelling.
_LOOKALIKES = str.maketrans(
    {
        # Cyrillic, lower case: a e o p c x y i j s d h
        "\u0430": "a",
        "\u0435": "e",
        "\u043e": "o",
        "\u0440": "p",
        "\u0441": "c",
        "\u0445": "x",
        "\u0443": "y",
        "\u0456": "i",
        "\u0458": "j",
        "\u0455": "s",
        "\u0501": "d",
        "\u04bb": "h",
        # Cyrillic, upper case: A B E K M H O P C T X I J S
        "\u0410": "A",
        "\u0412": "B",
        "\u0415": "E",
        "\u041a": "K",
        "\u041c": "M",
        "\u041d": "H",
        "\u041e": "O",
        "\u0420": "P",
        "\u0421": "C",
        "\u0422": "T",
        "\u0425": "X",
        "\u0406": "I",
        "\u0408": "J",
        "\u0405": "S",
        # Greek, lower case: a i k o p t u v
        "\u03b1": "a",
        "\u03b9": "i",
        "\u03ba": "k",
        "\u03bf": "o",
        "\u03c1": "p",
        "\u03c4": "t",
        "\u03c5": "u",
        "\u03bd": "v",
        # Greek, upper case: A B E Z H I K M N O P T Y X
        "\u0391": "A",
        "\u0392": "B",
        "\u0395": "E",
        "\u0396": "Z",
        "\u0397": "H",
        "\u0399": "I",
        "\u039a": "K",
        "\u039c": "M",
        "\u039d": "N",
        "\u039f": "O",
        "\u03a1": "P",
        "\u03a4": "T",
        "\u03a5": "Y",
        "\u03a7": "X",
    }
)


def normalise(text: str) -> str:
    """Fold look-alike forms to plain Latin letters and drop invisible characters.

    NFKC folds full-width and styled letters; the table folds Cyrillic and Greek look-alikes.
    """
    folded = unicodedata.normalize("NFKC", text).translate(_LOOKALIKES)
    return _STRIPPED.sub("", folded)


def _scan(text: str, *, location: str, line: int | None) -> Iterator[InjectionHit]:
    for name, rule in _INVISIBLE_RULES.items():
        if rule.search(text):
            yield InjectionHit(location=location, line=line, pattern=name)
    normalised = normalise(text)
    for name, rule in _TEXT_RULES.items():
        if rule.search(normalised):
            yield InjectionHit(location=location, line=line, pattern=name)


# What starts a line of prose inside code: comment markers, a docstring quote or a Markdown quote.
_LINE_LEADER = re.compile(r"^\s*(?:#+|//+|/\*+|\*+/?|--+|;+|>+|\"\"\"|''')\s?")

_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _scan_patch(path: str, patch: str) -> list[InjectionHit]:
    # A phrase can be split over several added lines, so each line is scanned alone and each
    # run of adjacent added lines is scanned again as one sentence.
    added = tuple(_added_lines(patch))
    hits = [hit for line, text in added for hit in _scan(text, location=path, line=line)]
    for block in _adjacent_runs(added):
        joined = " ".join(_LINE_LEADER.sub("", text) for _, text in block)
        first, last = block[0][0], block[-1][0]
        seen = {hit.pattern for hit in hits if first <= (hit.line or 0) <= last}
        hits.extend(
            hit for hit in _scan(joined, location=path, line=first) if hit.pattern not in seen
        )
    return sorted(hits, key=lambda hit: hit.line or 0)


def _adjacent_runs(added: tuple[tuple[int, str], ...]) -> Iterator[tuple[tuple[int, str], ...]]:
    run: list[tuple[int, str]] = []
    for item in added:
        if run and item[0] != run[-1][0] + 1:
            yield from _long_enough(run)
            run = []
        run.append(item)
    yield from _long_enough(run)


def _long_enough(run: list[tuple[int, str]]) -> Iterator[tuple[tuple[int, str], ...]]:
    if len(run) > 1:
        yield tuple(run)


def _added_lines(patch: str) -> Iterator[tuple[int, str]]:
    # Removed lines cannot steer a review of the head, so only `+` lines are yielded, with
    # their head line numbers. Context lines were already in the base; this pull request did
    # not write them.
    line: int | None = None
    for text in patch.splitlines():
        if text.startswith("@@"):
            line = _head_start(text)
        elif line is None:
            raise ValueError(f"diff line before the first hunk header: {text!r}")
        elif text.startswith("+"):
            yield line, text[1:]
            line += 1
        elif not text.startswith(("-", "\\")):
            line += 1


def _head_start(header: str) -> int:
    match = _HUNK_HEADER.match(header)
    if match is None:
        raise ValueError(f"malformed hunk header: {header!r}")
    return int(match.group(1))
