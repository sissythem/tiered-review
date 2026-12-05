from tiered_review.core.errors import (
    Dependency,
    UpstreamTimeoutError,
)


def test_upstream_errors_name_the_dependency_that_failed():
    error = UpstreamTimeoutError(Dependency.CLASSIFIER, "no answer after 10s")

    assert error.dependency is Dependency.CLASSIFIER
    assert str(error) == "classifier: no answer after 10s"
