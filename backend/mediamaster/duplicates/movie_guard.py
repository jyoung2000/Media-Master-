"""Check original parsed movie subtitles before trusting a shared match."""
import json

from sqlalchemy import select

from mediamaster.models import Identity, Match, ParsedNameRow
from mediamaster.organize.normalize import key_title, movie_subtitle


def conflicts(parsed, ident):
    title, subtitle = parsed.get("title"), movie_subtitle(parsed.get("alt_title"))
    if not title or not subtitle or ident.kind != "movie":
        return False
    full = key_title(f"{title} {subtitle}")
    return full not in {key_title(ident.title), key_title(ident.original_title)}


def check_group(db, members):
    rows = db.execute(select(ParsedNameRow.data, Identity)
                      .join(Match, Match.media_file_id == ParsedNameRow.media_file_id)
                      .join(Identity, Identity.id == Match.identity_id)
                      .where(ParsedNameRow.media_file_id.in_([m.media_file_id for m in members])))
    return not any(conflicts(json.loads(data), ident) for data, ident in rows)
