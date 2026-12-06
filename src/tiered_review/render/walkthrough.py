"""The walkthrough: one sticky comment per pull request, the human summary and the audit record.

Paths, titles and model names come from outside this tool, so every one goes through
`escape_markdown` before it reaches a table or a line. Finding titles are written by the model,
so credential-shaped strings are redacted from them first.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from enum import StrEnum
from urllib.parse import quote

from tiered_review.core.models import (
    ChangedFile,
    ClassifierVerdict,
    Finding,
    ReviewReport,
    Severity,
    Tier,
)
from tiered_review.core.redaction import redact_secrets
from tiered_review.core.tier import TriageResult
from tiered_review.render.marker import ReviewState, render_marker

MAX_FILE_ROWS = 50
_EVEN_ODDS = 0.5

# Backslash goes first, so the escapes added after it are not themselves escaped.
_MARKDOWN_ESCAPES = (
    ("\\", "\\\\"),
    ("|", "\\|"),
    ("`", "\\`"),
    ("<", "&lt;"),
    ("\r\n", " "),
    ("\n", " "),
    ("\r", " "),
)

_SIMPLE_CHECKS = (
    "classifier confident on review effort, risk and safe lane",
    "no protected paths touched",
    "no draft, unresolved-thread or failed-check gate tripped",
)

_SEVERITY_NOUNS: Mapping[Severity, tuple[str, str]] = {
    Severity.BLOCKING: ("blocking", "blocking"),
    Severity.SUGGESTION: ("suggestion", "suggestions"),
    Severity.NIT: ("nit", "nits"),
}


def escape_markdown(text: str) -> str:
    """Make untrusted text safe for one table cell or line: no pipes, code spans, HTML or breaks."""
    for old, new in _MARKDOWN_ESCAPES:
        text = text.replace(old, new)
    return text


def render_walkthrough(
    *,
    triage: TriageResult,
    report: ReviewReport | None,
    files: Sequence[ChangedFile],
    repository: str,
    mode_label: str,
    state: ReviewState,
    scope: str | None = None,
    carried_over: bool = False,
    notice: str | None = None,
) -> str:
    """The full comment body, ending with the marker that lets the next run find it.

    `scope` says what this run reviewed and why; `carried_over` that it reused an approval.
    `notice` explains a review that did not finish. It is this tool's own markdown, never
    escaped, so a command in it stays a code span rather than a mention.
    """
    sections = (
        "### tiered-review",
        _verdict_line(triage.tier, report, mode_label, carried_over=carried_over, notice=notice),
        _scope_section(scope),
        _reasons_section(triage),
        _classifier_section(triage.verdict),
        _changes_section(files),
        _findings_section(report, repository, state.head_sha),
        _audit_section(triage, report, mode_label, state),
        render_marker(state),
    )
    return "\n\n".join(section for section in sections if section) + "\n"


def _verdict_line(
    tier: Tier,
    report: ReviewReport | None,
    mode_label: str,
    *,
    carried_over: bool,
    notice: str | None,
) -> str:
    headline = f"**{tier.capitalize()}**"
    if notice is not None:
        return f"{headline} · {notice}"
    if carried_over:
        return f"{headline} · earlier approval carried over, the diff is unchanged"
    if report is None:
        return f"{headline} · triage only ({escape_markdown(mode_label)} mode)"
    counts = Counter(finding.severity for finding in report.findings)
    tally = ", ".join(_count(counts[severity], severity) for severity in Severity)
    return f"{headline} · reviewed by {escape_markdown(report.model)} · {tally}"


def _count(number: int, severity: Severity) -> str:
    singular, plural = _SEVERITY_NOUNS[severity]
    return f"{number} {singular if number == 1 else plural}"


def _scope_section(scope: str | None) -> str:
    if scope is None:
        return ""
    return f"#### Review scope\n\n{escape_markdown(scope)}"


def _reasons_section(triage: TriageResult) -> str:
    if triage.reasons:
        bullets = [escape_markdown(reason) for reason in triage.reasons]
    else:
        bullets = [*_SIMPLE_CHECKS, f"{triage.changed_lines} changed lines, within the limit"]
    return "\n".join(["#### Why this tier", "", *(f"- {bullet}" for bullet in bullets)])


def _classifier_section(verdict: ClassifierVerdict | None) -> str:
    if verdict is None:
        return "#### Classifier\n\nclassifier unavailable"
    rows = (
        ("review effort", *_top(verdict.review_effort)),
        ("risk", *_top(verdict.risk_tier)),
        ("review status", *_top(verdict.review_status)),
        ("safe lane", *_yes_no(verdict.safe_lane)),
        ("reviewer injection", *_yes_no(verdict.reviewer_injection)),
    )
    lines = [f"| {question} | {answer} | {p:.2f} |" for question, answer, p in rows]
    return "\n".join(["#### Classifier", "", "| Question | Answer | P |", "|---|---|---|", *lines])


def _top[E: StrEnum](distribution: Mapping[E, float]) -> tuple[str, float]:
    option = max(distribution, key=lambda key: distribution[key])
    return str(option), distribution[option]


def _yes_no(probability: float) -> tuple[str, float]:
    return ("yes", probability) if probability >= _EVEN_ODDS else ("no", 1 - probability)


def _changes_section(files: Sequence[ChangedFile]) -> str:
    rows = [
        f"| {escape_markdown(file.path)} | +{file.additions} / -{file.deletions} | {file.status} |"
        for file in files[:MAX_FILE_ROWS]
    ]
    lines = ["#### Changes", "", "| File | +/- | Status |", "|---|---|---|", *rows]
    hidden = len(files) - MAX_FILE_ROWS
    if hidden > 0:
        lines += ["", f"... and {hidden} more {'file' if hidden == 1 else 'files'}"]
    return "\n".join(lines)


def _findings_section(report: ReviewReport | None, repository: str, head_sha: str) -> str:
    if report is None:
        return ""
    counts = Counter(finding.severity for finding in report.findings)
    rows = [f"| {severity} | {counts[severity]} |" for severity in Severity]
    lines = ["#### Findings", "", "| Severity | Count |", "|---|---|", *rows]
    blocking = [f for f in report.findings if f.severity is Severity.BLOCKING]
    if blocking:
        links = (_finding_link(finding, repository, head_sha) for finding in blocking)
        lines += ["", "Blocking:", "", *(f"- {link}" for link in links)]
    return "\n".join(lines)


def _finding_link(finding: Finding, repository: str, head_sha: str) -> str:
    lines = f"L{finding.start_line}-L{finding.end_line}"
    url = f"https://github.com/{repository}/blob/{head_sha}/{quote(finding.path)}#{lines}"
    location = escape_markdown(f"{finding.path}:{finding.start_line}").replace("]", "\\]")
    title, _ = redact_secrets(finding.title)
    return f"[{location}]({url}) {escape_markdown(title)}"


def _audit_section(
    triage: TriageResult, report: ReviewReport | None, mode_label: str, state: ReviewState
) -> str:
    rows = (
        ("head", state.head_sha),
        ("base", state.base_sha),
        ("model", report.model if report else "none"),
        ("cost", f"{report.cost_usd:.4f} USD" if report else "none"),
        ("tier", triage.tier),
        ("mode", mode_label),
        ("changed lines", str(triage.changed_lines)),
    )
    table = [f"| {name} | {escape_markdown(value)} |" for name, value in rows]
    body = ["| Field | Value |", "|---|---|", *table]
    return "\n".join(["<details>", "<summary>Audit</summary>", "", *body, "", "</details>"])
