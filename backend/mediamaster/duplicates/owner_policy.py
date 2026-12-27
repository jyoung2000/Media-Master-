"""Video duplicate policy: a preferred copy is not permission to remove its peers."""
from collections import Counter
import math
from pathlib import Path
import re

from mediamaster.config import get_settings
from mediamaster.pipeline.media_types import SUBTITLE_EXTENSIONS

OTHER_AUDIO = re.compile(r"commentary|descriptive|audio description|described video|isolated score|music only|\b(?:AD|DVS)\b", re.I)
SUBS = SUBTITLE_EXTENSIONS | {'.sup', '.idx', '.sub', '.smi', '.vtt', '.ttml', '.scc'}


def lang(value):
    name = str(value or '').lower().strip().replace('_', '-').split('-')[0]
    return 'eng' if name in ('eng','en','english') else name


def english(info):
    roles = info.get('track_roles')
    if roles is None:
        return any(lang(v) == 'eng' for v in info.get('audio_langs', []))
    for kind, code, title, flags in roles:
        if (kind == 'audio' and lang(code) == 'eng' and not OTHER_AUDIO.search(title or '')
                and not set(flags).intersection({'comment','visual_impaired','descriptions','clean_effects','karaoke','lyrics'})):
            return True
    return False


def known(i):
    d = i.get('duration')
    return (not i.get('error') and isinstance(d, (int,float)) and math.isfinite(d) and d > 0
            and bool(i.get('audio_codecs')) and all(i['audio_codecs']) and i.get('has_video', True))


def preferred(files):
    """Intersect maxima; do not turn a trade-off into permission to discard another copy."""
    if not files or not all(known(i) for i in files):
        return [], 'Missing audio or runtime evidence'
    count = max(len(i['audio_codecs']) for i in files)
    duration = max(i['duration'] for i in files)
    best = [i for i in files if english(i) and len(i['audio_codecs']) == count and i['duration'] == duration]
    if not best:
        return [], 'No English program audio' if not any(map(english, files)) else 'English audio, track count or runtime conflict'
    return best, 'English program audio, most audio tracks and longest runtime'


def has_external(path):
    if not get_settings().review_external_subtitles:
        return False
    path = Path(path)
    stem = path.stem.casefold()
    try:
        for entry in path.parent.iterdir():
            name = entry.name.casefold()
            if name in ('subs', 'subtitles', 'captions'):
                return True
            if entry.suffix.lower() in SUBS and name.startswith(stem) and name[len(stem):].startswith(('.', '-', '_', ' ')):
                return True
    except OSError:
        return True
    return False


def has_subs(i):
    return bool(i.get('sub_langs') or i.get('sub_untagged') or i.get('sub_count') or
                any(t[0] == 'subtitle' for t in i.get('track_roles', [])))


def block(a, b, identical=False):
    if not known(a) or not known(b):
        return 'Missing audio or runtime evidence'
    if not english(a):
        return 'Keeper needs tagged English program audio'
    if len(a['audio_codecs']) < len(b['audio_codecs']):
        return 'Keep the copy with more audio tracks'
    if a['duration'] < b['duration']:
        return 'Keep the longer runtime'
    if a['duration'] - b['duration'] > 2:
        return 'Different runtimes; possible different cuts'
    if has_subs(a) != has_subs(b) or (not identical and (has_subs(a) or has_subs(b))):
        return 'Keep subtitle variants for review'
    if not identical:
        # Extra audio is a preference only. Distinct dubs and accessibility mixes stay protected.
        def roles(i):
            return Counter((lang(code), title or '', tuple(flags)) for kind,code,title,flags in i.get('track_roles',[]) if kind=='audio')
        if (not roles(b) <= roles(a) or not Counter(map(lang,b.get('audio_langs',[]))) <= Counter(map(lang,a.get('audio_langs',[])))
                or b.get('audio_untagged') or a.get('audio_untagged') or (b.get('channels') or 0) > (a.get('channels') or 0)):
            return 'Audio languages, roles or channels require review'
    return None
