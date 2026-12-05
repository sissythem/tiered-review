"""The labelled set: one JSON object per line, naming a pull request and a human's tier."""

from typing import Annotated

from pydantic import Field, ValidationError

from tiered_review.core.errors import TieredReviewError
from tiered_review.core.models import Schema, Tier


class InvalidDatasetError(TieredReviewError):
    """A line of the labelled set is not valid JSON or does not fit the entry schema."""


class BenchmarkEntry(Schema):
    repository: Annotated[str, Field(pattern=r"^[\w.-]+/[\w.-]+$")]
    number: Annotated[int, Field(ge=1)]
    label: Annotated[Tier, Field(description="The tier a human gave the pull request")]
    note: Annotated[str, Field(description="Why the human chose the label")] = ""


def parse_dataset(text: str, *, source: str) -> tuple[BenchmarkEntry, ...]:
    """Parse every non-blank line, naming the first bad one.

    Raises:
        InvalidDatasetError: a line is malformed, or a pull request appears twice.
    """
    entries: list[BenchmarkEntry] = []
    seen: set[tuple[str, int]] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = BenchmarkEntry.model_validate_json(line)
        except ValidationError as error:
            fields = ", ".join(".".join(map(str, e["loc"])) or "line" for e in error.errors())
            raise InvalidDatasetError(f"{source}:{line_number}: invalid {fields}") from error
        key = (entry.repository, entry.number)
        if key in seen:
            raise InvalidDatasetError(f"{source}:{line_number}: {key[0]}#{key[1]} appears twice")
        seen.add(key)
        entries.append(entry)
    return tuple(entries)
