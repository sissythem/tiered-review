"""Redact credential-shaped strings from model-written text before it is published.

The review agent runs with an API key in its environment and reads text an attacker wrote.
If an injection talks it into quoting a secret, this is the last check before the secret
lands in a pull request comment. It recognises formats, not secrets: a key that has been
encoded or split up gets through, which is why the reviewer's key should be a dedicated,
spend-limited one.
"""

import re
from collections.abc import Mapping

REDACTED = "[redacted]"

# Each pattern needs a vendor prefix or a fixed structure, so commit shas, hashes and other
# plain hex never match. The specific `sk-` formats come before the generic one.
SECRET_PATTERNS: Mapping[str, re.Pattern[str]] = {
    "anthropic": re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    "openrouter": re.compile(r"sk-or-v1-[A-Za-z0-9]{32,}"),
    "openai_project": re.compile(r"sk-proj-[A-Za-z0-9_-]{20,}"),
    "openai": re.compile(r"\bsk-[A-Za-z0-9]{32,}"),
    "github": re.compile(r"\b(?:gh[opsur]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})"),
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "slack": re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    # An unterminated block is redacted to the end, since the rest is still key material.
    "private_key": re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
        re.DOTALL,
    ),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"),
}


def redact_secrets(text: str) -> tuple[str, int]:
    """The text with every credential-shaped string replaced, and how many were replaced."""
    total = 0
    for pattern in SECRET_PATTERNS.values():
        text, count = pattern.subn(REDACTED, text)
        total += count
    return text, total
