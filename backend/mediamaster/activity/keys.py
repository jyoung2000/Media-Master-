"""Writer lock keys of a set of paths (plan §3.4): the folder each path is in, `lr:<id>` for a library
folder and `wr:<id>` for a New files folder. Paths outside every folder have no key."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session

from mediamaster import sizes


def keys_for(db: Session, paths: Iterable[str]) -> list[str]:
    rs = sizes.roots(db)
    out: set[str] = set()
    for p in paths:
        r = sizes.root_for(rs, p)
        if r is not None:
            out.add(r.key)
    return sorted(out)
