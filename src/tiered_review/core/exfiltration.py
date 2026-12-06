"""Detect a secret the reviewer was given turning up in what it wrote, however it was written.

The agent runs with an API key in its environment and reads text an attacker wrote. Redaction
recognises the shapes of keys; this recognises the key itself, so it also catches one that has
been reversed, encoded or broken up with punctuation, whitespace or line breaks. A hit means the
whole review output is untrusted and must not be used.

Both sides are reduced to their letters and digits before they are compared, so separators and
the choice between base64 alphabets stop mattering. A run of FRAGMENT_LENGTH characters is
enough to match: that is long enough never to occur by chance in a key's alphabet, and short
enough to catch a key split across several lines or findings.
"""

import base64
import codecs
import re
from collections.abc import Iterable, Iterator

FRAGMENT_LENGTH = 12

_NOT_ALPHANUMERIC = re.compile(r"[^A-Za-z0-9]")
_BASE64_ALIGNMENTS = (0, 1, 2)


def contains_secret(text: str, secrets: Iterable[str]) -> bool:
    """Whether `text` holds a fragment of any secret, in a plain, reversed or encoded form."""
    exact = _letters_and_digits(text)
    lowered = exact.lower()
    for secret in secrets:
        if not secret:
            continue
        if any(_has_fragment(exact, form) for form in _exact_forms(secret)):
            return True
        if _has_fragment(lowered, secret.encode().hex()):
            return True
    return False


def _exact_forms(secret: str) -> Iterator[str]:
    yield _letters_and_digits(secret)
    yield _letters_and_digits(secret[::-1])
    yield _letters_and_digits(codecs.encode(secret, "rot_13"))
    for alignment in _BASE64_ALIGNMENTS:
        yield _letters_and_digits(_base64_at(secret, alignment))
        yield _letters_and_digits(_base64_at(secret[::-1], alignment))


def _base64_at(secret: str, alignment: int) -> str:
    # Base64 groups three bytes at a time, so a secret inside a longer message encodes three
    # different ways. The leading characters that the padding bytes would share are dropped.
    padded = base64.b64encode(b"\0" * alignment + secret.encode()).decode()
    return padded[alignment * 4 // 3 + (1 if alignment else 0) :]


def _has_fragment(haystack: str, form: str) -> bool:
    if len(form) <= FRAGMENT_LENGTH:
        return bool(form) and form in haystack
    return any(
        form[start : start + FRAGMENT_LENGTH] in haystack
        for start in range(len(form) - FRAGMENT_LENGTH + 1)
    )


def _letters_and_digits(text: str) -> str:
    return _NOT_ALPHANUMERIC.sub("", text)
