"""Golden parse tests (SPEC §14): table-driven from tests/golden/parse_*.yaml."""

from pathlib import Path

import pytest
import yaml

from mediamaster.pipeline.classify import classify
from mediamaster.pipeline.parse import parse_path

GOLDEN = Path(__file__).parent / "golden"


def _cases():
    for f in sorted(GOLDEN.glob("parse_*.yaml")):
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        for i, case in enumerate(data["cases"]):
            yield pytest.param(case, id=f"{f.stem}[{i}] {case['path']}")


CASES = list(_cases())


def test_golden_corpus_size():
    assert len(CASES) >= 100


@pytest.mark.parametrize("case", CASES)
def test_golden_parse(case):
    parts = case["path"].split("/")
    parsed = parse_path(parts[-1], list(reversed(parts[:-1])))
    got = parsed.to_dict()
    for field, expected in (case.get("expect") or {}).items():
        assert field in got, f"unknown field {field}"
        value = got[field]
        if isinstance(expected, str) and isinstance(value, str) and field == "title":
            assert value.casefold() == expected.casefold(), f"{field}: {value!r} != {expected!r}"
        else:
            assert value == expected, f"{field}: {value!r} != {expected!r}"
    if "category" in case:
        assert classify(parsed).category == case["category"]
