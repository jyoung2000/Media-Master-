"""SPEC §13 rule 2 / §8.5: exactly one function in the backend removes files.

Greps the backend for every file-removal call. Any hit outside the executor module fails,
and inside it os.unlink may appear exactly once (in its one removal function)."""

from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "mediamaster"
EXECUTOR = BACKEND / "duplicates" / "executor.py"
PATTERN = re.compile(
    r"\bos\s*\.\s*(remove|unlink|removedirs)\b"  # os.remove / os.unlink / os.removedirs
    r"|\.unlink\s*\("  # Path.unlink(), p.unlink()
    r"|\bshutil\s*\.\s*rmtree\b|\brmtree\b"
    r"|send2trash"
    r"|\bfrom\s+os\s+import\b[^\n]*\b(remove|unlink)\b"
    r"|\bfrom\s+shutil\s+import\b[^\n]*\brmtree\b"
)


def _hits(path: Path) -> list[str]:
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        code = line.split("#", 1)[0]
        if PATTERN.search(code):
            out.append(f"{path.relative_to(BACKEND)}:{n}: {line.strip()}")
    return out


def test_no_file_removal_outside_the_executor():
    hits = []
    for p in sorted(BACKEND.rglob("*.py")):
        if p != EXECUTOR:
            hits += _hits(p)
    assert hits == [], "file removal outside the executor:\n" + "\n".join(hits)


def test_executor_has_exactly_one_removal_call():
    assert EXECUTOR.exists()
    src = EXECUTOR.read_text(encoding="utf-8")
    calls = [h for h in _hits(EXECUTOR)]
    assert len(calls) == 1, calls
    assert "os.unlink(" in calls[0]
    # ...and it sits in the one removal function.
    fn = re.search(r"\ndef (_remove_file)\(.*?(?=\ndef |\Z)", src, re.S)
    assert fn and "os.unlink(" in fn.group(0)


def test_pattern_catches_every_form():
    for bad in ("os.remove(p)", "os.unlink(p)", "Path(p).unlink()", "p.unlink(missing_ok=True)",
                "shutil.rmtree(d)", "send2trash(p)", "from os import remove",
                "from shutil import rmtree"):
        assert PATTERN.search(bad), bad
    for ok in ("os.rmdir(d)", "os.rename(a, b)", "unlinked = 1"):
        assert not PATTERN.search(ok), ok
