"""One inline review comment per finding.

The title, body and suggestion come from the model, so they are untrusted. An HTML comment
could hide text from readers, or forge the walkthrough's marker, and an `@` mention would
notify whoever the model names. Both are broken with a zero-width joiner, which leaves the
text readable. The suggestion is code a human may commit, so it is left byte for byte and kept
inside a fence it cannot close.
"""

import re

from tiered_review.core.models import Finding
from tiered_review.render.walkthrough import escape_markdown

_ZERO_WIDTH_JOINER = "‍"
_HTML_COMMENT = re.compile(r"<!--")
# A mention is `@` followed by a login or team character; e-mail addresses are caught too,
# which costs nothing since the joiner is invisible.
_MENTION = re.compile(r"@(?=[\w-])")
_BACKTICK_RUN = re.compile(r"`+")
_MIN_FENCE = 3


def render_finding_comment(finding: Finding) -> str:
    """The comment body for one finding: label, title, explanation and optional suggestion."""
    label = f"**{finding.severity}** · {finding.dimension}"
    title = f"**{_neutralise(escape_markdown(finding.title))}**"
    sections = [label, title, _neutralise(finding.body.strip())]
    if finding.suggestion is not None:
        sections.append(_suggestion_block(finding.suggestion))
    return "\n\n".join(sections)


def _neutralise(text: str) -> str:
    text = _HTML_COMMENT.sub(f"<{_ZERO_WIDTH_JOINER}!--", text)
    return _MENTION.sub(f"@{_ZERO_WIDTH_JOINER}", text)


def _suggestion_block(suggestion: str) -> str:
    longest = max((len(run) for run in _BACKTICK_RUN.findall(suggestion)), default=0)
    fence = "`" * max(_MIN_FENCE, longest + 1)
    # An empty block suggests deleting the lines, so an empty suggestion gets no blank line.
    content = suggestion if not suggestion or suggestion.endswith("\n") else f"{suggestion}\n"
    return f"{fence}suggestion\n{content}{fence}"
