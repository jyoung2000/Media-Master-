"""PNG / JPEG optimization with identical pixels (plan §6.8).

The libraries (pyoxipng, mozjpeg-lossless-optimization, Pillow) are imported inside the
functions that use them, never at startup (idle RAM, SPEC §3.1).

The walkers here read headers only. They take either bytes or an mmap, so a scan of a 200 MB
picture holds a few chunk headers in memory, not the file (a JPEG's entropy-coded data is
searched for its next marker, never copied)."""

from __future__ import annotations

import io
import re
import struct
import zlib

from mediamaster.compress import MAX_PIXELS

PNG_SIG = b"\x89PNG\r\n\x1a\n"
WORDS = {
    "trailing": ("This picture has extra data after its end, such as a motion photo's video; it is left as "
                 "it is."),
    "no_end": "The end of this picture could not be found, so it is left as it is.",
    "thumbnail": ("This JPEG has a JFIF thumbnail, which the optimizer would drop, so it is left as it is."),
    "unreadable": "The image could not be read.",
    "animated": "Animated PNG: it is left alone.",
    "png16": "16-bit colour PNG: it can't be checked exactly, so it is left alone.",
    "too_big": "More than 50 megapixels: it is left alone.",
}
TOOLS_MISSING = "The image tools are not installed, so images can't be optimized."
_ENTROPY_END = re.compile(rb"\xff(?=[^\x00\xd0-\xd7\xff])")  # a marker after entropy-coded data


def _be16(data, i: int) -> int:
    return struct.unpack(">H", data[i:i + 2])[0]


def _png_layout(data) -> tuple[list[tuple[bytes, int, int]], int | None]:
    """(name, start, end) of each chunk up to and including IEND, read from the chunk headers,
    and the end of IEND (None when the chunks run out or one runs past the file's end)."""
    chunks: list[tuple[bytes, int, int]] = []
    if data[:8] != PNG_SIG:
        return chunks, None
    n, i = len(data), 8
    while i + 8 <= n:
        size = struct.unpack(">I", data[i:i + 4])[0]
        end = i + 12 + size
        if end > n:
            return chunks, None
        kind = bytes(data[i + 4:i + 8])
        chunks.append((kind, i, end))
        if kind == b"IEND":
            return chunks, end
        i = end
    return chunks, None


def _jpeg_layout(data) -> tuple[list[tuple[int, int, int]], int | None]:
    """(marker, start, end) of every marker segment from the start of the file to the
    end-of-image marker, in order, including any after the first scan; and the end of that
    marker (None when the file stops, or a byte where a marker should be is not FF, before it).
    The entropy-coded data after a start of scan is searched for the next marker, not read."""
    segs: list[tuple[int, int, int]] = []
    n = len(data)
    if data[:2] != b"\xff\xd8":
        return segs, None
    i = 2
    while True:
        if i + 2 > n or data[i] != 0xFF:
            return segs, None  # cannot tell where the picture ends
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker == 0xD9:
            return segs, i + 2
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:  # standalone markers
            i += 2
            continue
        if i + 4 > n:
            return segs, None
        size = _be16(data, i + 2)
        end = i + 2 + size
        if size < 2 or end > n:
            return segs, None
        segs.append((marker, i, end))
        if marker == 0xDA:  # start of scan: entropy-coded data follows, ends at the next marker
            m = _ENTROPY_END.search(data, end)
            if m is None:
                return segs, None
            i = m.start()
        else:
            i = end


def _jpeg_has_thumbnail(data, segs) -> bool:
    """A JFIF thumbnail (in the JFIF APP0 itself) or a JFXX extension (APP0 'JFXX')."""
    for marker, s, e in segs:
        if marker != 0xE0:
            continue
        body = bytes(data[s + 4:e])
        if body[:5] == b"JFXX\x00":
            return True
        if body[:5] == b"JFIF\x00" and len(body) >= 14 and body[12] * body[13] > 0:
            return True
    return False


def _problem(code: str) -> tuple[str, str]:
    return code, WORDS[code]


def problem(data, ext: str) -> tuple[str, str] | None:
    """(reason_code, words) when the picture cannot be left to the optimizer: it is not a PNG
    or JPEG; its end cannot be found with certainty; bytes come after its end (a motion photo's
    video, say); or a JPEG has a JFIF thumbnail, which the optimizer drops. None when it is
    whole. `data` may be bytes or an mmap; only headers and entropy-coded data are searched."""
    if ext == ".png":
        if data[:8] != PNG_SIG:
            return _problem("unreadable")
        _chunks, end = _png_layout(data)
    else:
        if data[:2] != b"\xff\xd8":
            return _problem("unreadable")
        segs, end = _jpeg_layout(data)
    if end is None:
        return _problem("no_end")
    if end != len(data):
        return _problem("trailing")
    if ext != ".png" and _jpeg_has_thumbnail(data, segs):
        return _problem("thumbnail")
    return None


def _jpeg_segments(data: bytes) -> list[tuple[int, bytes]]:
    """(marker, whole segment) of every APPn and COM segment, in the file's order, except an
    Adobe APP14: its colour transform changes the pixels, which the pixel comparison covers
    (the optimizer writes its own flags, as tRNS is left out for PNG)."""
    segs, _end = _jpeg_layout(data)
    out = []
    for m, s, e in segs:
        if m == 0xEE and bytes(data[s + 4:s + 9]) == b"Adobe":
            continue
        if m == 0xFE or 0xE0 <= m <= 0xEF:
            out.append((m, bytes(data[s:e])))
    return out


def _png_ancillary(data: bytes, skip_trns: bool) -> list[tuple[bytes, bytes]]:
    """(name, content) of every ancillary chunk other than the image data, in order, whole
    chunks compared as they are. An iCCP is compared by its inflated profile: the optimizer
    recompresses it and may rename the profile, which keeps the profile. A tRNS is left out
    when the pixel comparison (RGBA, which carries the transparency) already covers it."""
    out = []
    chunks, _end = _png_layout(data)
    for kind, start, end in chunks:
        if not kind[0] & 0x20 or kind == b"IDAT":
            continue
        if skip_trns and kind == b"tRNS":
            continue
        content = bytes(data[start:end])
        if kind == b"iCCP":
            rest = content[8:-4].partition(b"\x00")[2]
            try:
                content = zlib.decompress(rest[1:])
            except zlib.error:
                pass
        out.append((kind, content))
    return out


def _jpeg_label(marker: int, segment: bytes) -> str:
    body = segment[4:]
    if marker == 0xFE:
        return "comment"
    if body.startswith(b"http://ns.adobe.com/xap/"):
        return "XMP (APP1)"
    if body.startswith(b"Exif\x00\x00"):
        return "EXIF (APP1)"
    if body.startswith(b"ICC_PROFILE"):
        return "ICC profile (APP2)"
    return f"APP{marker - 0xE0}"


def _missing_in_order(wanted: list, got: list):
    """The first wanted item that is not in `got`, taking `got` in order; None when all are."""
    j = 0
    for item in wanted:
        while j < len(got) and got[j] != item:
            j += 1
        if j == len(got):
            return item
        j += 1
    return None


def _missing_any(wanted: list, got: list):
    """The first wanted item that `got` lacks, each `got` item matching once; None when all
    are there. JPEG APPn segments are a set: libjpeg writes JFIF first whatever the source's
    order, and the bytes of each are compared."""
    left = list(got)
    for item in wanted:
        if item not in left:
            return item
        left.remove(item)
    return None


def inspect(data: bytes, ext: str) -> tuple[str, str] | None:
    """(reason_code, words) when the image is left alone, else None. Cheap header checks
    first; then Pillow opens it (headers only) for the pixel count."""
    found = problem(data, ext)
    if found:
        return found
    if ext == ".png":
        chunks, _end = _png_layout(data)
        for kind, start, end in chunks:
            if kind == b"IHDR" and end - start >= 25:
                depth, ctype = data[start + 16], data[start + 17]
                if depth == 16 and ctype in (2, 4, 6):
                    return "png16", WORDS["png16"]
            elif kind == b"acTL":
                return "animated", WORDS["animated"]
            elif kind == b"IDAT":
                break
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if getattr(im, "is_animated", False):
                return "animated", WORDS["animated"]
    except Exception:  # noqa: BLE001 - any decoder error: left alone, in plain words
        return "unreadable", WORDS["unreadable"]
    if w * h > MAX_PIXELS:
        return "too_big", WORDS["too_big"]
    return None


def optimize(data: bytes, ext: str) -> bytes:
    if ext == ".png":
        import oxipng

        # Defaults keep metadata chunks; optimize_alpha and scale_16 stay off.
        return oxipng.optimize_from_memory(data, level=4)
    import mozjpeg_lossless_optimization as mj

    # copy=ALL is required: the default drops EXIF, which loses the orientation tag.
    return mj.optimize(data, copy=mj.COPY_MARKERS.ALL)


def _decoded(data: bytes, png: bool):
    from PIL import Image

    im = Image.open(io.BytesIO(data))
    im.load()
    meta = {"text": dict(getattr(im, "text", {}) or {}) if png else None, "exif": im.info.get("exif")}
    if png and not im.mode.startswith("I"):
        rgba = im.convert("RGBA")
        return im.size, "RGBA", rgba.tobytes(), meta
    return im.size, im.mode, im.tobytes(), meta


def verify(src: bytes, out: bytes, ext: str) -> str | None:
    """None when the optimized image decodes to exactly the same pixels with the same
    metadata, and keeps every APPn / COM segment (JPEG) or ancillary chunk (PNG) of the source;
    otherwise the plain words. A source that is not whole (see `problem`) is refused: a second
    guard, since the scan and the job's own check skip such files first."""
    found = problem(src, ext)
    if found:
        return found[1]
    png = ext == ".png"
    try:
        a = _decoded(src, png)
        b = _decoded(out, png)
    except Exception:  # noqa: BLE001
        return "The optimized image could not be read back."
    if a[0] != b[0]:
        return "The optimized image has a different size in pixels."
    if a[1] != b[1] or a[2] != b[2]:
        return "The optimized image's pixels are not identical."
    if png and a[3]["text"] != b[3]["text"]:
        return "The PNG text was not kept."
    if not png and a[3]["exif"] and a[3]["exif"] != b[3]["exif"]:
        return "The JPEG's EXIF data was not kept."
    if png:
        covered = not a[1].startswith("I")  # RGBA pixels carry a tRNS; 16-bit grey does not
        lost = _missing_in_order(_png_ancillary(src, covered), _png_ancillary(out, covered))
        if lost is not None:
            return (f"The PNG's {lost[0].decode('latin-1')} chunk was not kept, so the optimized file "
                    "was not used.")
    else:
        lost = _missing_any(_jpeg_segments(src), _jpeg_segments(out))
        if lost is not None:
            return (f"The JPEG's {_jpeg_label(*lost)} segment was not kept, so the optimized file "
                    "was not used.")
    return None
