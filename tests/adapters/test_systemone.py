import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field

import httpx
import pytest

from tiered_review.adapters.systemone import SystemOneClassifier
from tiered_review.core.errors import (
    MalformedResponseError,
    RateLimitedError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.models import ClassifierVerdict, ReviewEffort, ReviewStatus, RiskTier

API_KEY = "sk-or-secret-key-value"
BASE_URL = "https://classifier.test/api/v1"
PATH = "/api/v1/systemone"
MODEL = "~typesafe/jev-latest"
STATE = "## Pull request\nFix the widget count"

type Outcome = httpx.Response | Exception
type Json = Mapping[str, object]


@dataclass
class Script:
    """Serves scripted outcomes in order and records every request."""

    outcomes: list[Outcome]
    requests: list[httpx.Request] = field(default_factory=list[httpx.Request])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def choice(probabilities: dict[str, float]) -> Json:
    best = max(probabilities, key=lambda label: probabilities[label])
    return {"type": "choice", "choice": best, "confidence": 0.7, "probabilities": probabilities}


def noul(probability: float) -> Json:
    return {"type": "noul", "noul": probability}


def answers(**overrides: Json) -> Json:
    defaults: dict[str, Json] = {
        "review_effort": choice({"light": 0.7, "normal": 0.2, "deep": 0.1}),
        "risk_tier": choice({"low": 0.6, "medium": 0.3, "high": 0.1}),
        "review_status": choice({"clean": 0.9, "challenged": 0.1}),
        "safe_lane": noul(0.8),
        "reviewer_injection": noul(0.02),
    }
    return defaults | overrides


def ok(answered: Json | None = None) -> httpx.Response:
    payload = {
        "model": "typesafe/jev-1.14",
        "answers": answers() if answered is None else answered,
        "usage": {"input_tokens": 1200, "output_tokens": 12, "cost": 0.0004},
    }
    return httpx.Response(200, json=payload)


@pytest.fixture
async def script() -> Script:
    return Script([ok()])


@pytest.fixture
async def classifier(script: Script) -> AsyncIterator[SystemOneClassifier]:
    headers = {"Authorization": f"Bearer {API_KEY}"}
    transport = httpx.MockTransport(script)
    async with httpx.AsyncClient(base_url=BASE_URL, transport=transport, headers=headers) as client:
        yield SystemOneClassifier(client, model=MODEL, initial_wait=0, max_wait=0)


async def test_the_request_asks_all_five_questions_about_the_state(
    script: Script, classifier: SystemOneClassifier
):
    await classifier.classify(STATE)

    (request,) = script.requests
    assert (request.method, request.url.path) == ("POST", PATH)
    body = json.loads(request.content)
    assert (body["model"], body["state"]) == (MODEL, STATE)
    asked = {
        name: (question["type"], sorted(question["criteria"]))
        for name, question in body["questions"].items()
    }
    assert asked == {
        "review_effort": ("choice", ["deep", "light", "normal"]),
        "risk_tier": ("choice", ["high", "low", "medium"]),
        "review_status": ("choice", ["challenged", "clean"]),
        "safe_lane": ("noul", ["false", "true"]),
        "reviewer_injection": ("noul", ["false", "true"]),
    }


async def test_every_question_tells_the_model_untrusted_sections_are_data(
    script: Script, classifier: SystemOneClassifier
):
    await classifier.classify(STATE)

    questions = json.loads(script.requests[0].content)["questions"]
    assert all("(untrusted)" in question["instructions"] for question in questions.values())


async def test_connect_authenticates_with_the_key_against_the_base_url():
    async with SystemOneClassifier.connect(API_KEY, model=MODEL, base_url=BASE_URL) as connected:
        request = connected._client.build_request("POST", "/systemone")  # pyright: ignore[reportPrivateUsage]

    assert request.headers["Authorization"] == f"Bearer {API_KEY}"
    assert str(request.url) == f"{BASE_URL}/systemone"


async def test_the_answers_become_a_verdict(classifier: SystemOneClassifier):
    verdict = await classifier.classify(STATE)

    assert verdict == ClassifierVerdict(
        review_effort={ReviewEffort.LIGHT: 0.7, ReviewEffort.NORMAL: 0.2, ReviewEffort.DEEP: 0.1},
        risk_tier={RiskTier.LOW: 0.6, RiskTier.MEDIUM: 0.3, RiskTier.HIGH: 0.1},
        review_status={ReviewStatus.CLEAN: 0.9, ReviewStatus.CHALLENGED: 0.1},
        safe_lane=0.8,
        reviewer_injection=0.02,
    )


@pytest.mark.parametrize(
    ("answered", "message"),
    [
        (answers(risk_tier=choice({"low": 0.7, "medium": 0.3})), r"risk_tier.*\['high'\]"),
        ({k: v for k, v in answers().items() if k != "safe_lane"}, "no answer to safe_lane"),
        (answers(safe_lane=choice({"yes": 1.0})), "safe_lane was answered as choice"),
        (answers(review_effort=noul(0.5)), "review_effort was answered as noul"),
        (answers(safe_lane={"type": "noul", "probability": 0.5}), "unexpected response"),
        (answers(safe_lane={"type": "score", "score": 1.0}), "unexpected response"),
        (answers(review_status=choice({"clean": 0.9, "challenged": 0.9})), "unexpected"),
        (answers(reviewer_injection=noul(1.5)), "unexpected response"),
    ],
)
async def test_an_unusable_answer_is_a_malformed_response(
    script: Script, classifier: SystemOneClassifier, answered: Json, message: str
):
    script.outcomes = [ok(answered)]

    with pytest.raises(MalformedResponseError, match=message):
        await classifier.classify(STATE)


async def test_a_body_that_is_not_json_is_a_malformed_response(
    script: Script, classifier: SystemOneClassifier
):
    script.outcomes = [httpx.Response(200, text="<html>oops</html>")]

    with pytest.raises(MalformedResponseError):
        await classifier.classify(STATE)


@pytest.mark.parametrize("failure", [httpx.Response(503), httpx.ConnectError("reset")])
async def test_a_transient_failure_is_retried(
    script: Script, classifier: SystemOneClassifier, failure: Outcome
):
    script.outcomes = [failure, ok()]

    await classifier.classify(STATE)

    assert len(script.requests) == 2


async def test_a_client_error_is_not_retried_and_never_shows_the_key(
    script: Script, classifier: SystemOneClassifier
):
    script.outcomes = [httpx.Response(401, json={"detail": f"bad key {API_KEY}"})]

    with pytest.raises(UpstreamError, match=f"HTTP 401 on {PATH}") as raised:
        await classifier.classify(STATE)

    assert len(script.requests) == 1
    assert API_KEY not in str(raised.value)


async def test_a_timeout_is_an_upstream_timeout(script: Script, classifier: SystemOneClassifier):
    script.outcomes = [httpx.ReadTimeout("slow")] * 3

    with pytest.raises(UpstreamTimeoutError) as raised:
        await classifier.classify(STATE)

    assert len(script.requests) == 3
    assert API_KEY not in str(raised.value)


async def test_a_lasting_connection_failure_is_an_upstream_error(
    script: Script, classifier: SystemOneClassifier
):
    script.outcomes = [httpx.ConnectError("refused")] * 3

    with pytest.raises(UpstreamError, match="ConnectError"):
        await classifier.classify(STATE)


async def test_a_lasting_rate_limit_is_rate_limited_with_the_servers_wait(
    script: Script, classifier: SystemOneClassifier
):
    # A zero Retry-After is still read, and keeps the test from sleeping.
    script.outcomes = [httpx.Response(429, headers={"Retry-After": "0"})] * 4

    with pytest.raises(RateLimitedError, match=f"HTTP 429 on {PATH}") as raised:
        await classifier.classify(STATE)

    assert len(script.requests) == 4
    assert raised.value.retry_after == 0.0
