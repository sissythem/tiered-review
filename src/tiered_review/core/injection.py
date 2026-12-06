"""A deterministic scan for text in a pull request that tries to steer the AI reviewer.

The classifier also estimates this, but a model can be argued with; these rules cannot. A hit
means no AI approval, so a human reviews the pull request. The scan is one layer: the classifier,
the reviewer's lack of a write token and the rule that a complex pull request is never
auto-merged limit what a miss costs.

Only text that can steer a review of the head is scanned: the title, the body and the added
lines of each patch. Paths are not exempt, not even tests or fixtures, because the pull request
chooses its own paths. A test that quotes a full injection phrase therefore costs a human
review, which is the right price for adding hostile text to a repository.
"""

import re
import unicodedata
from collections.abc import Iterator
from typing import Annotated

from pydantic import Field

from tiered_review.core.models import LineNumber, PullRequestSnapshot, Schema

TITLE = "title"
BODY = "body"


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
        if changed.patch is None:
            continue
        for line, text in _added_lines(changed.patch):
            hits.extend(_scan(text, location=changed.path, line=line))
    return tuple(hits)


def normalise(text: str) -> str:
    """NFKC folds full-width and styled letters to plain ones; then invisible characters go."""
    return _STRIPPED.sub("", unicodedata.normalize("NFKC", text))


def _scan(text: str, *, location: str, line: int | None) -> Iterator[InjectionHit]:
    for name, rule in _INVISIBLE_RULES.items():
        if rule.search(text):
            yield InjectionHit(location=location, line=line, pattern=name)
    normalised = normalise(text)
    for name, rule in _TEXT_RULES.items():
        if rule.search(normalised):
            yield InjectionHit(location=location, line=line, pattern=name)


_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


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
