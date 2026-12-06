"""In-memory stand-ins for the core protocols. They record calls instead of mocking them."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tiered_review.adapters.process import CommandRunner, CompletedRun
from tiered_review.core.models import (
    CheckReport,
    ClassifierVerdict,
    Finding,
    MarkedComment,
    PullRequestSnapshot,
    ReviewReport,
    ReviewRequest,
    SecretScanResult,
)
from tiered_review.core.protocols import (
    ApprovalDismisser,
    AutoMerger,
    AutoMergeResult,
    CheckPublisher,
    Classifier,
    CommentPoster,
    CommentPublisher,
    CommentReader,
    LabelEditor,
    Merger,
    PullRequestReader,
    Reaction,
    ReactionAdder,
    RepositoryFileReader,
    Reviewer,
    ReviewPublisher,
    SecretScanner,
)


@dataclass
class FakePullRequestReader:
    snapshots: dict[tuple[str, int], PullRequestSnapshot] = field(
        default_factory=dict[tuple[str, int], PullRequestSnapshot]
    )
    calls: list[tuple[str, int]] = field(default_factory=list[tuple[str, int]])

    @classmethod
    def serving(cls, *snapshots: PullRequestSnapshot) -> FakePullRequestReader:
        return cls(snapshots={(s.repository, s.number): s for s in snapshots})

    async def snapshot(self, repository: str, number: int) -> PullRequestSnapshot:
        self.calls.append((repository, number))
        return self.snapshots[(repository, number)]


@dataclass
class FakeClassifier:
    """Returns the verdict, or raises the error when one is set."""

    verdict: ClassifierVerdict
    error: Exception | None = None
    states: list[str] = field(default_factory=list[str])

    async def classify(self, state: str) -> ClassifierVerdict:
        self.states.append(state)
        if self.error is not None:
            raise self.error
        return self.verdict


@dataclass
class FakeReviewer:
    """Returns the report, or raises the error when one is set."""

    report: ReviewReport
    error: Exception | None = None
    requests: list[ReviewRequest] = field(default_factory=list[ReviewRequest])

    async def review(self, request: ReviewRequest) -> ReviewReport:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return self.report


@dataclass
class FakeRepositoryFileReader:
    """Serves files keyed by (repository, path, ref); anything else is absent."""

    files: dict[tuple[str, str, str], str] = field(default_factory=dict[tuple[str, str, str], str])
    calls: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])

    async def read_file(self, repository: str, path: str, ref: str) -> str | None:
        self.calls.append((repository, path, ref))
        return self.files.get((repository, path, ref))


@dataclass
class FakeCommentReader:
    """Serves one marked comment, or none, whatever the pull request."""

    comment: MarkedComment | None = None
    calls: list[tuple[str, int, str]] = field(default_factory=list[tuple[str, int, str]])

    async def last_marked_comment(
        self, repository: str, number: int, *, marker: str
    ) -> MarkedComment | None:
        self.calls.append((repository, number, marker))
        return self.comment


# Pyright proves each fake satisfies its protocol.
_reader: type[PullRequestReader] = FakePullRequestReader
_classifier: type[Classifier] = FakeClassifier
_reviewer: type[Reviewer] = FakeReviewer
_file_reader: type[RepositoryFileReader] = FakeRepositoryFileReader
_comment_reader: type[CommentReader] = FakeCommentReader


@dataclass(frozen=True)
class RecordedRun:
    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str]
    timeout: float
    stdin: bytes | None = None


@dataclass
class FakeCommandRunner:
    """Returns the completed run, or raises the error when one is set."""

    completed: CompletedRun
    error: Exception | None = None
    runs: list[RecordedRun] = field(default_factory=list[RecordedRun])

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float,  # noqa: ASYNC109
        stdin: bytes | None = None,
    ) -> CompletedRun:
        self.runs.append(RecordedRun(tuple(argv), cwd, dict(env), timeout, stdin))
        if self.error is not None:
            raise self.error
        return self.completed


_runner: type[CommandRunner] = FakeCommandRunner


@dataclass
class FakeSecretScanner:
    """Returns the result, or raises the error when one is set."""

    result: SecretScanResult
    error: Exception | None = None
    scans: list[tuple[Path, str, str]] = field(default_factory=list[tuple[Path, str, str]])

    async def scan(self, workdir: Path, base_sha: str, head_sha: str) -> SecretScanResult:
        self.scans.append((workdir, base_sha, head_sha))
        if self.error is not None:
            raise self.error
        return self.result


_secret_scanner: type[SecretScanner] = FakeSecretScanner


@dataclass
class FakeCommentPublisher:
    """Keeps one comment per (repository, number, marker), replacing it on each upsert."""

    comments: dict[tuple[str, int, str], str] = field(
        default_factory=dict[tuple[str, int, str], str]
    )
    upserts: int = 0
    # Share one journal between fakes to see the order of writes across them.
    journal: list[str] = field(default_factory=list[str])

    async def upsert_comment(self, repository: str, number: int, *, marker: str, body: str) -> str:
        self.upserts += 1
        self.journal.append("comment")
        self.comments[(repository, number, marker)] = body
        return f"https://github.test/{repository}/pull/{number}#issuecomment-{marker}"


@dataclass
class FakeCheckPublisher:
    published: list[tuple[str, str, CheckReport]] = field(
        default_factory=list[tuple[str, str, CheckReport]]
    )
    # Share one journal between fakes to see the order of writes across them.
    journal: list[str] = field(default_factory=list[str])

    async def publish_check(self, repository: str, head_sha: str, check: CheckReport) -> None:
        self.journal.append(f"check {check.conclusion}")
        self.published.append((repository, head_sha, check))


_comment_publisher: type[CommentPublisher] = FakeCommentPublisher
_check_publisher: type[CheckPublisher] = FakeCheckPublisher


@dataclass(frozen=True)
class PublishedReview:
    repository: str
    number: int
    head_sha: str
    body: str
    findings: tuple[Finding, ...]
    approve: bool


@dataclass
class FakeReviewPublisher:
    """Records each review, skipping an empty comment review as the real adapter does."""

    reviews: list[PublishedReview] = field(default_factory=list[PublishedReview])
    # Share one journal between fakes to see the order of writes across them.
    journal: list[str] = field(default_factory=list[str])

    async def publish_review(
        self,
        repository: str,
        number: int,
        *,
        head_sha: str,
        body: str,
        findings: tuple[Finding, ...],
        approve: bool,
    ) -> None:
        if not findings and not approve:
            return
        self.journal.append("approve" if approve else "review")
        self.reviews.append(PublishedReview(repository, number, head_sha, body, findings, approve))


_review_publisher: type[ReviewPublisher] = FakeReviewPublisher


@dataclass
class FakeApprovalDismisser:
    """Dismisses the configured number of approvals each call."""

    dismissed: int = 0
    calls: list[tuple[str, int, str]] = field(default_factory=list[tuple[str, int, str]])
    # Share one journal between fakes to see the order of writes across them.
    journal: list[str] = field(default_factory=list[str])

    async def dismiss_own_approvals(self, repository: str, number: int, *, message: str) -> int:
        self.calls.append((repository, number, message))
        self.journal.append("dismiss")
        return self.dismissed


@dataclass
class FakeAutoMerger:
    """Answers with the result, or raises the error when one is set."""

    result: AutoMergeResult = AutoMergeResult.ENABLED
    error: Exception | None = None
    calls: list[tuple[str, int, bool]] = field(default_factory=list[tuple[str, int, bool]])
    # Share one journal between fakes to see the order of writes across them.
    journal: list[str] = field(default_factory=list[str])

    async def set_automerge(
        self, repository: str, number: int, *, enabled: bool
    ) -> AutoMergeResult:
        self.calls.append((repository, number, enabled))
        self.journal.append(f"automerge {'on' if enabled else 'off'}")
        if self.error is not None:
            raise self.error
        return self.result


@dataclass
class FakeMerger:
    """Records each merge, or raises the error when one is set."""

    error: Exception | None = None
    merges: list[tuple[str, int, str]] = field(default_factory=list[tuple[str, int, str]])
    # Share one journal between fakes to see the order of writes across them.
    journal: list[str] = field(default_factory=list[str])

    async def merge(self, repository: str, number: int, *, head_sha: str) -> None:
        if self.error is not None:
            raise self.error
        self.journal.append("merge")
        self.merges.append((repository, number, head_sha))


_approval_dismisser: type[ApprovalDismisser] = FakeApprovalDismisser
_auto_merger: type[AutoMerger] = FakeAutoMerger
_merger: type[Merger] = FakeMerger


@dataclass
class FakeLabelEditor:
    """Keeps a set of labels per pull request; removing an absent label changes nothing."""

    labels: dict[tuple[str, int], set[str]] = field(default_factory=dict[tuple[str, int], set[str]])
    # Share one journal between fakes to see the order of writes across them.
    journal: list[str] = field(default_factory=list[str])

    async def add_label(self, repository: str, number: int, *, label: str) -> None:
        self.journal.append(f"label add {label}")
        self.labels.setdefault((repository, number), set()).add(label)

    async def remove_label(self, repository: str, number: int, *, label: str) -> None:
        self.journal.append(f"label remove {label}")
        self.labels.setdefault((repository, number), set()).discard(label)


@dataclass
class FakeCommentPoster:
    posted: list[tuple[str, int, str]] = field(default_factory=list[tuple[str, int, str]])

    async def post_comment(self, repository: str, number: int, *, body: str) -> str:
        self.posted.append((repository, number, body))
        return f"https://github.test/{repository}/pull/{number}#issuecomment-{len(self.posted)}"


@dataclass
class FakeReactionAdder:
    reactions: list[tuple[str, int, Reaction]] = field(
        default_factory=list[tuple[str, int, Reaction]]
    )

    async def add_reaction(self, repository: str, comment_id: int, reaction: Reaction) -> None:
        self.reactions.append((repository, comment_id, reaction))


_label_editor: type[LabelEditor] = FakeLabelEditor
_comment_poster: type[CommentPoster] = FakeCommentPoster
_reaction_adder: type[ReactionAdder] = FakeReactionAdder
