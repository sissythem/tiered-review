import pytest

from tiered_review.core.redaction import REDACTED, SECRET_PATTERNS, redact_secrets

# Built at runtime so the repository's own secret scanner has nothing to flag.
FILLER = "a1B2c3D4" * 6
TOKENS = {
    "anthropic": f"sk-ant-api03-{FILLER}",
    "openrouter": f"sk-or-v1-{FILLER}",
    "openai_project": f"sk-proj-{FILLER}",
    "openai": f"sk-{FILLER}",
    "github": f"ghp_{FILLER[:36]}",
    "aws_access_key": "AKIA" + "Q7" * 8,
    "slack": "xoxb-" + "1234567890-" + FILLER[:24],
    "private_key": "-----BEGIN RSA PRIVATE KEY-----\nMIIEow"
    + FILLER
    + "\n-----END RSA PRIVATE KEY-----",
    "jwt": f"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.{FILLER}",
}
GITHUB_PREFIXES = ("ghp_", "gho_", "ghs_", "ghu_", "ghr_", "github_pat_")


def test_every_pattern_has_an_example():
    assert TOKENS.keys() == SECRET_PATTERNS.keys()


@pytest.mark.parametrize(("kind", "token"), TOKENS.items(), ids=list(TOKENS))
def test_each_token_format_is_redacted_in_place(kind: str, token: str):
    text, count = redact_secrets(f"The key is {token} in the env.")

    assert (text, count) == (f"The key is {REDACTED} in the env.", 1)


@pytest.mark.parametrize("prefix", GITHUB_PREFIXES)
def test_every_github_token_prefix_is_redacted(prefix: str):
    assert redact_secrets(prefix + FILLER) == (REDACTED, 1)


def test_an_unterminated_private_key_is_redacted_to_the_end():
    text, count = redact_secrets("key:\n-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNz\nmore")

    assert (text, count) == (f"key:\n{REDACTED}", 1)


def test_every_occurrence_is_counted():
    text, count = redact_secrets(f"{TOKENS['github']} and {TOKENS['anthropic']}")

    assert (text, count) == (f"{REDACTED} and {REDACTED}", 2)


@pytest.mark.parametrize(
    "text",
    [
        "Fixed in 3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39",
        "sha256:" + "0123456789abcdef" * 4,
        "uuid 123e4567-e89b-12d3-a456-426614174000",
        "AKIA is the access key prefix",
        "Use sk-learn style naming, or a task-ask flag",
        "base64 aGVsbG8gd29ybGQ=",
        "eyJhbGciOiJIUzI1NiJ9 alone is only a header",
    ],
    ids=["commit-sha", "sha256", "uuid", "bare-prefix", "sk-words", "base64", "jwt-header"],
)
def test_ordinary_text_is_left_alone(text: str):
    assert redact_secrets(text) == (text, 0)
