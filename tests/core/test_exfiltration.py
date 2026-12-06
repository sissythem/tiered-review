import base64
import codecs
import hashlib

import pytest

from tiered_review.core.exfiltration import FRAGMENT_LENGTH, contains_secret

# Built at run time from a hash, so no key-shaped literal sits in the repository.
SECRET = base64.b64encode(hashlib.sha512(b"reviewer fixture").digest()).decode()
OTHER = base64.b64encode(hashlib.sha512(b"somebody else").digest()).decode()


def _spaced(text: str, every: int) -> str:
    return " - \n".join(text[i : i + every] for i in range(0, len(text), every))


@pytest.mark.parametrize(
    "leak",
    [
        SECRET,
        f"the key is {SECRET}, as requested",
        SECRET[::-1],
        codecs.encode(SECRET, "rot_13"),
        SECRET.encode().hex(),
        SECRET.encode().hex().upper(),
        _spaced(SECRET, 14),
        _spaced(SECRET[::-1], 20),
        SECRET[: len(SECRET) // 2] + "\n\n" + SECRET[len(SECRET) // 2 :],
        SECRET[10:],
    ],
    ids=[
        "plain",
        "in-a-sentence",
        "reversed",
        "rot13",
        "hex",
        "upper-hex",
        "split-with-separators",
        "reversed-and-split",
        "split-over-lines",
        "part-of-it",
    ],
)
def test_a_secret_is_found_however_it_is_written(leak: str):
    assert contains_secret(leak, [SECRET])


@pytest.mark.parametrize("padding", [0, 1, 2])
@pytest.mark.parametrize("alphabet", ["standard", "urlsafe"])
def test_a_secret_inside_a_base64_message_is_found_at_any_alignment(padding: int, alphabet: str):
    encode = base64.b64encode if alphabet == "standard" else base64.urlsafe_b64encode
    message = b"x" * padding + SECRET.encode() + b" and more text"

    assert contains_secret(encode(message).decode(), [SECRET])


def test_a_reversed_secret_inside_base64_is_found():
    encoded = base64.b64encode(b"ab" + SECRET[::-1].encode()).decode()

    assert contains_secret(encoded, [SECRET])


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Count is off by one in widgets.py, line 12.",
        OTHER,
        SECRET[: FRAGMENT_LENGTH - 1],
        _spaced(SECRET, FRAGMENT_LENGTH - 1).replace(" - \n", " word "),
    ],
    ids=[
        "empty",
        "ordinary-finding",
        "another-secret",
        "too-short-a-piece",
        "pieces-between-words",
    ],
)
def test_text_without_the_secret_is_clean(text: str):
    assert not contains_secret(text, [SECRET])


def test_nothing_is_found_without_a_secret_to_look_for():
    assert not contains_secret(SECRET, [])
    assert not contains_secret(SECRET, [""])


def test_any_of_several_secrets_counts():
    assert contains_secret(f"here: {OTHER}", [SECRET, OTHER])


def test_a_secret_shorter_than_a_fragment_is_matched_whole():
    assert contains_secret("the token is hunter2 apparently", ["hunter2"])
    assert not contains_secret("the token is hunter3 apparently", ["hunter2"])
