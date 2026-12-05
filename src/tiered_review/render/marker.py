"""The hidden marker that finds the walkthrough comment again and records what it covered.

The state travels as compact JSON inside an HTML comment, so GitHub hides it from readers.
"""

from typing import Annotated, Literal

from pydantic import Field, ValidationError

from tiered_review.core.errors import Dependency, MalformedResponseError
from tiered_review.core.models import Schema, Tier

MARKER_PREFIX = "<!-- tiered-review:state "
_MARKER_SUFFIX = " -->"
# Escaping the angle brackets means no JSON value can close the comment early with `-->`.
_JSON_ESCAPES = str.maketrans({"<": "\\u003c", ">": "\\u003e"})


class ReviewState(Schema):
    version: Literal[1] = 1
    head_sha: str
    base_sha: str
    tier: Tier
    reviewed: Annotated[bool, Field(description="True when an AI review ran, not triage only")]
    patch_id: Annotated[
        str | None, Field(description="`git patch-id --stable` of base...head, when known")
    ] = None
    # Defaulted so markers written before the field existed still parse under version 1.
    approved: Annotated[bool, Field(description="True when that run approved")] = False


def render_marker(state: ReviewState) -> str:
    return f"{MARKER_PREFIX}{state.model_dump_json().translate(_JSON_ESCAPES)}{_MARKER_SUFFIX}"


def find_state(comment_body: str) -> ReviewState | None:
    """The state in the last marker of the comment, or None when the comment has no marker.

    A marker that does not parse raises rather than reading as "no marker": the caller would
    otherwise post a second walkthrough beside a comment a human has edited. Failing loudly
    leaves one comment and an error that names the problem.
    """
    start = comment_body.rfind(MARKER_PREFIX)
    if start == -1:
        return None
    payload_start = start + len(MARKER_PREFIX)
    end = comment_body.find(_MARKER_SUFFIX, payload_start)
    if end == -1:
        raise MalformedResponseError(Dependency.GITHUB, "walkthrough marker is not closed")
    try:
        return ReviewState.model_validate_json(comment_body[payload_start:end])
    except ValidationError as error:
        raise MalformedResponseError(
            Dependency.GITHUB, f"walkthrough marker is corrupt: {error.error_count()} errors"
        ) from error
