"""AniDB HTTP API client (https://wiki.anidb.net/HTTP_API_Definition).

ext_id is the AniDB anime id (aid). One lookup returns the whole series with its episode
list (gzip-compressed XML; httpx decompresses it). AniDB has **no title search**: titles
are searched offline against the anime-titles dump (`fetch_titles_dump` /
`parse_titles_dump`, at most one download per 24 hours, enforced by the scheduler).

AniDB reports errors as an XML body (`<error>Banned</error>`) with HTTP 200. Such a body
is never served from the cache (its TTL is 0), never retried, and pauses the source queue:
24 hours when banned, otherwise 1 hour. The daily cap (200 lookups) and the 1-per-4-s
spacing come from the catalogue and are enforced by the scheduler.
"""

from __future__ import annotations

import gzip
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path

from mediamaster.sources.base import (
    Attribution,
    BadKey,
    Candidate,
    Category,
    Details,
    EpisodeRef,
    Kind,
    NoKey,
    NotFound,
    NotReachable,
    NumberingScheme,
    SourceError,
    SourcePaused,
    year_of,
)
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.scheduler import (
    BACKGROUND,
    DAY,
    INTERACTIVE,
    TTL_AIRING,
    TTL_ENDED,
    TTL_NOT_FOUND,
    Scheduler,
)

TITLES_DUMP_URL = "http://anidb.net/api/anime-titles.dat.gz"
PROTOVER = "1"
BAN_PAUSE = DAY
ERROR_PAUSE = 3600.0
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_ERROR_BODY = re.compile(r"\s*(<\?xml[^>]*\?>\s*)?<error\b", re.IGNORECASE)
_UNSAFE = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
# resource types in <resources>: 2 = MyAnimeList, 43 = IMDb, 44 = TMDB (not live-verified)
_RESOURCES = {"2": "mal", "43": "imdb", "44": "tmdb"}


class NoTitleSearch(SourceError):
    code = "no_search"


def _is_error(body) -> bool:
    return isinstance(body, str) and _ERROR_BODY.match(body) is not None


def _ttl(body) -> float:
    if _is_error(body):
        return TTL_NOT_FOUND if "not found" in body.lower() else 0.0
    if isinstance(body, str) and re.search(r"<enddate>\s*\d", body):
        return TTL_ENDED
    return TTL_AIRING


def parse_xml(text: str) -> ET.Element:
    """Parse an AniDB answer. DOCTYPE / ENTITY declarations are refused outright, so
    entity-expansion tricks never reach the parser."""
    if _UNSAFE.search(text or ""):
        raise NotReachable("anidb", "AniDB sent something that is not valid data.")
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        raise NotReachable("anidb", "AniDB sent something that is not valid data.") from None


def parse_titles_dump(path: str | Path) -> Iterator[tuple[int, str, str, str]]:
    """Rows of the anime-titles dump: (aid, type, language, title).

    Format: gzip text, one `aid|type|lang|title` per line, `#` lines are comments.
    Type: 1 primary, 2 synonym, 3 short, 4 official."""
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split("|", 3)
            if len(parts) != 4 or not parts[0].isdigit():
                continue
            yield int(parts[0]), parts[1], parts[2], parts[3]


class AniDBProvider:
    id = "anidb"
    categories = {Category.ANIME}
    scheme = NumberingScheme.ENTRIES
    requires = list(SOURCES["anidb"].requires)
    attribution: Attribution = SOURCES["anidb"].attribution  # type: ignore[assignment]

    def __init__(self, scheduler: Scheduler, config: Callable[[], dict],
                 lane: int = BACKGROUND) -> None:
        """`config` returns the settings dict from `get_anidb` (host, port, client,
        clientver)."""
        self.s = scheduler
        self._config = config
        self.lane = lane

    def _endpoint(self) -> tuple[str, dict]:
        c = self._config() or {}
        if not c.get("client"):
            raise NoKey(self.id, "AniDB needs the client name you registered there.")
        url = f"http://{c.get('host') or 'api.anidb.net'}:{int(c.get('port') or 9001)}/httpapi"
        return url, {"client": str(c["client"]), "clientver": str(c.get("clientver") or "1"),
                     "protover": PROTOVER}

    def _fail(self, body: str) -> None:
        """Handle an `<error>` body: pause the queue, never retry."""
        try:
            msg = (parse_xml(body).text or "").strip()
        except SourceError:
            msg = ""
        low = msg.lower()
        if "not found" in low:
            raise NotFound(self.id, "AniDB has no entry for this.")
        now = self.s.clock.now()
        q = self.s.queue_now(self.id)
        if "banned" in low:
            until = now + BAN_PAUSE
            q.pause(until, "AniDB reported a ban", halve=False)
            raise SourcePaused(self.id, "AniDB has banned this client for now. mediamaster "
                                        "will leave AniDB alone for 24 hours.", until)
        until = now + ERROR_PAUSE
        if "client" in low:
            q.pause(until, "AniDB refused the client name", halve=False)
            raise BadKey(self.id, "AniDB did not accept the client name and version. Check "
                                  "them under API keys; AniDB is paused for 1 hour.")
        q.pause(until, f"AniDB answered with an error: {msg or 'unknown'}", halve=False)
        raise SourcePaused(self.id, f"AniDB answered with an error ({msg or 'unknown'}); "
                                    "paused for 1 hour.", until)

    async def _anime(self, ext_id: str, **kw) -> ET.Element:
        if not ext_id.isdigit():
            raise ValueError(f"not an AniDB id: {ext_id!r}")
        url, params = self._endpoint()
        body = await self.s.get_json(self.id, url, params={**params, "request": "anime",
                                                           "aid": ext_id},
                                     parse="text", ttl=_ttl, lane=kw.pop("lane", self.lane),
                                     headers={"Accept": "application/xml, text/xml"}, **kw)
        if _is_error(body):
            self._fail(body)
        root = parse_xml(body or "")
        if root.tag != "anime":
            raise NotReachable(self.id, "AniDB sent something that is not valid data.")
        return root

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        raise NoTitleSearch(self.id, "AniDB cannot search by title online. mediamaster "
                                     "searches its downloaded AniDB title list instead.")

    @staticmethod
    def _titles(root: ET.Element) -> tuple[str, str | None, list[str]]:
        rows = [(t.get("type"), t.get(_XML_LANG), (t.text or "").strip())
                for t in root.findall("titles/title")]
        main = next((v for ty, _, v in rows if ty == "main" and v), "")
        en = next((v for ty, lang, v in rows if ty == "official" and lang == "en" and v), None)
        original = next((v for ty, lang, v in rows if ty == "official" and lang == "ja" and v),
                        None)
        shown = en or main
        alts: list[str] = []
        for _, _, v in rows:
            if v and v != shown and v not in alts:
                alts.append(v)
        return shown, original, alts

    def _details(self, ext_id: str, root: ET.Element) -> Details:
        title, original, alts = self._titles(root)
        typ = (root.findtext("type") or "").strip()
        end = (root.findtext("enddate") or "").strip()
        count = (root.findtext("episodecount") or "").strip()
        lengths = [int(e.findtext("length")) for e in root.findall("episodes/episode")
                   if (e.findtext("length") or "").strip().isdigit()
                   and (e.find("epno") is not None and e.find("epno").get("type") == "1")]
        return Details(self.id, ext_id, Kind.MOVIE if typ == "Movie" else Kind.SERIES, title,
                       year_of(root.findtext("startdate")), original, alts,
                       status="ended" if end else "airing",
                       runtime_minutes=lengths[0] if lengths else None,
                       episode_count=int(count) if count.isdigit() else None,
                       external_ids=self._ids(ext_id, root))

    async def details(self, ext_id: str) -> Details:
        return self._details(ext_id, await self._anime(ext_id))

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        root = await self._anime(ext_id)
        out: list[EpisodeRef] = []
        for e in root.findall("episodes/episode"):
            epno = e.find("epno")
            if epno is None:
                continue
            raw = (epno.text or "").strip()
            kind = epno.get("type")
            if kind == "1" and raw.isdigit():
                season, num = 1, int(raw)
                absolute: int | None = num
            elif kind == "2" and raw[1:].isdigit():
                season, num, absolute = 0, int(raw[1:]), None
            else:
                continue  # credits, trailers, parodies, other
            titles = {t.get(_XML_LANG): (t.text or "").strip() for t in e.findall("title")}
            title = titles.get("en") or titles.get("x-jat") or next(
                (v for v in titles.values() if v), None)
            length = (e.findtext("length") or "").strip()
            out.append(EpisodeRef(season, num, absolute, title or None,
                                  (e.findtext("airdate") or "").strip() or None,
                                  int(length) if length.isdigit() else None))
        out.sort(key=lambda r: (r.season == 0, r.season or 0, r.episode or 0))
        return out

    @staticmethod
    def _ids(ext_id: str, root: ET.Element) -> dict[str, str]:
        out = {"anidb": ext_id}
        for res in root.findall("resources/resource"):
            key = _RESOURCES.get(res.get("type") or "")
            if not key or key in out:
                continue
            for ident in res.findall("externalentity/identifier"):
                v = (ident.text or "").strip()
                if v and (key == "imdb" or v.isdigit()):
                    out[key] = v
                    break
        return out

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return self._ids(ext_id, await self._anime(ext_id))

    async def test(self) -> None:
        # Cache first on purpose: requesting the same anime more than once a day can get a
        # client banned, so a repeated Test within 24 hours answers from the cache.
        await self._anime("1", lane=INTERACTIVE, wait_if_paused=False)

    async def fetch_titles_dump(self, dest_path: str | Path) -> dict:
        """Download the anime-titles dump. The 24-hour claim is taken first, so a failed
        download is not retried until the next day."""
        await self.s.claim_titles_dump(self.id)
        return await self.s.download(self.id, TITLES_DUMP_URL, str(dest_path))
