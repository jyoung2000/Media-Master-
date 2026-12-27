"""Check the installed package against the checkout and record the assets actually served."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

import mediamaster


def inventory(root):
    root = Path(root)
    files = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        if path.is_symlink():
            raise ValueError(f"Unexpected link {path}")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if not files:
        raise ValueError(f"Empty release directory {root}")
    return files


def compare(expected, installed):
    missing = sorted(expected.keys() - installed.keys())
    extra = sorted(installed.keys() - expected.keys())
    changed = sorted(k for k in expected.keys() & installed.keys() if expected[k] != installed[k])
    if missing or extra or changed:
        raise SystemExit(f"Release mismatch. Missing {missing}, unexpected {extra}, changed {changed}")


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", type=Path, help="Checkout root for the build check")
    group.add_argument("--manifest", type=argparse.FileType("r"), help="Expected JSON, or - for stdin")
    args = parser.parse_args()
    package = Path(mediamaster.__file__).resolve().parent
    backend = inventory(package)
    frontend = inventory("/app/frontend")
    if "index.html" not in frontend or not any(name.endswith(".js") for name in frontend):
        raise SystemExit("Missing frontend bundle")
    if args.source:
        compare(inventory(args.source / "backend/mediamaster"), backend)
        json.dump({"backend": backend, "frontend": frontend}, sys.stdout, sort_keys=True)
    else:
        expected = json.load(args.manifest)
        compare(expected["backend"], backend)
        compare(expected["frontend"], frontend)
        print(f"Verified {len(backend)} backend and {len(frontend)} frontend files.")


if __name__ == "__main__":
    main()
