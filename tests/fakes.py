"""In-memory stand-ins for the core protocols. They record calls instead of mocking them."""

from dataclasses import dataclass, field

from tiered_review.core.models import (
    ClassifierVerdict,
    PullRequestSnapshot,
    ReviewReport,
    ReviewRequest,
)
from tiered_review.core.protocols import (
    Classifier,
    PullRequestReader,
    RepositoryFileReader,
    Reviewer,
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


# Pyright proves each fake satisfies its protocol.
_reader: type[PullRequestReader] = FakePullRequestReader
_classifier: type[Classifier] = FakeClassifier
_reviewer: type[Reviewer] = FakeReviewer
_file_reader: type[RepositoryFileReader] = FakeRepositoryFileReader
