from pathlib import Path

import pytest

from tiered_review.benchmark.dataset import BenchmarkEntry, InvalidDatasetError, parse_dataset
from tiered_review.core.models import Tier

SAMPLE = Path(__file__).parents[2] / "benchmarks" / "sample.jsonl"


def test_parses_each_line_and_skips_blank_ones():
    text = (
        '{"repository": "octo/widgets", "number": 7, "label": "simple", "note": "typo"}\n'
        "\n"
        '{"repository": "octo/widgets", "number": 8, "label": "complex"}\n'
    )

    entries = parse_dataset(text, source="set.jsonl")

    assert entries == (
        BenchmarkEntry(repository="octo/widgets", number=7, label=Tier.SIMPLE, note="typo"),
        BenchmarkEntry(repository="octo/widgets", number=8, label=Tier.COMPLEX),
    )


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("not json", "set.jsonl:2: invalid"),
        (
            '{"repository": "octo/widgets", "number": 8, "label": "trivial"}',
            "set.jsonl:2: invalid label",
        ),
        (
            '{"repository": "octo/widgets", "number": 8, "label": "simple", "tier": 1}',
            "invalid tier",
        ),
        ('{"repository": "widgets", "number": 8, "label": "simple"}', "invalid repository"),
        (
            '{"repository": "octo/widgets", "number": 7, "label": "complex"}',
            "octo/widgets#7 appears twice",
        ),
    ],
    ids=["not-json", "unknown-label", "unknown-key", "bad-repository", "duplicate"],
)
def test_names_the_first_bad_line(line: str, message: str):
    text = '{"repository": "octo/widgets", "number": 7, "label": "simple"}\n' + line

    with pytest.raises(InvalidDatasetError, match=message):
        parse_dataset(text, source="set.jsonl")


def test_the_shipped_sample_parses_with_both_labels():
    entries = parse_dataset(SAMPLE.read_text(encoding="utf-8"), source=str(SAMPLE))

    assert {entry.label for entry in entries} == set(Tier)
    assert all(entry.note for entry in entries)
