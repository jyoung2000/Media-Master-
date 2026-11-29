"""PNG / JPEG optimization with identical pixels (plan §6.8).

The libraries (pyoxipng, mozjpeg-lossless-optimization, Pillow) are imported inside the
functions that use them, never at startup (idle RAM, SPEC §3.1)."""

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
    "animated": "Animated PNG: it is left alone.",
    "png16": "16-bit colour PNG: it can't be checked exactly, so it is left alone.",
    "too_big": "More than 50 megapixels: it is left alone.",
    "unreadable": "The image could not be read.",
}
TOOLS_MISSING = "The image tools are not installed, so images can't be optimized."


def _png_chunks(data: bytes):
    i = 8
    while i + 8 <= len(data):
        n = struct.unpack(">I", data[i:i + 4])[0]
        kind = data[i + 4:i + 8]
        yield kind, data[i + 8:i + 8 + n]
        if kind == b"IEND":
            return
        i += 12 + n


def _be16(data: bytes, i: int) -> int:
    return struct.unpack(">H", data[i:i + 2])[0]


def content_end(data: bytes) -> int | None:
    """Offset just past the picture's end: a JPEG's end-of-image marker or a PNG's IEND chunk.
    None when the picture has no such end (not a PNG or JPEG, or cut short)."""
    if data.startswith(PNG_SIG):
        for kind, start, end in _png_spans(data):
            if kind == b"IEND":
                return end
        return None
    if not data.startswith(b"\xff\xd8"):
        return None
    i = 2
    while i + 2 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker == 0xD9:
            return i + 2
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:  # standalone markers
            i += 2
            continue
        if i + 4 > len(data):
            return None
        n = _be16(data, i + 2)
        if marker == 0xDA:  # start of scan: entropy-coded data follows, ends at the next marker
            m = _ENTROPY_END.search(data, i + 2 + n)
            if m is None:
                return None
            i = m.start()
            continue
        i += 2 + n
    return None


_ENTROPY_END = re.compile(rb"\xff(?=[^\x00\xd0-\xd7\xff])")


def _png_spans(data: bytes):
    i = 8
    while i + 8 <= len(data):
        n = struct.unpack(">I", data[i:i + 4])[0]
        kind = data[i + 4:i + 8]
        yield kind, i, i + 12 + n
        if kind == b"IEND":
            return
        i += 12 + n


def trailing_bytes(data: bytes) -> int:
    """How many bytes come after the picture's end (a motion photo's video, say). 0 when none,
    and when the end cannot be found (the decoder decides that)."""
    end = content_end(data)
    return 0 if end is None else len(data) - end


def _jpeg_segments(data: bytes) -> list[tuple[int, bytes]]:
    """(marker, whole segment) of every APPn and COM segment before the image data, in order."""
    out, i = [], 2
    while i + 4 <= len(data) and data[i] == 0xFF and data[i + 1] not in (0xDA, 0xD9):
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        n = _be16(data, i + 2)
        if marker == 0xFE or 0xE0 <= marker <= 0xEF:
            out.append((marker, data[i:i + 2 + n]))
        i += 2 + n
    return out


def _png_ancillary(data: bytes) -> list[tuple[bytes, bytes]]:
    """(name, content) of every ancillary chunk other than the image data, in order, whole
    chunks compared as they are. An iCCP is compared by its inflated profile: the optimizer
    recompresses it and may rename the profile, which keeps the profile."""
    out = []
    for kind, start, end in _png_spans(data):
        if not kind[0] & 0x20 or kind == b"IDAT":
            continue
        content = data[start:end]
        if kind == b"iCCP":
            rest = data[start + 8:end - 4].partition(b"\x00")[2]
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


def inspect(data: bytes, ext: str) -> tuple[str, str] | None:
    """(reason_code, words) when the image is left alone, else None. Cheap header checks
    first; then Pillow opens it (headers only) for the pixel count."""
    if trailing_bytes(data):
        return "trailing", WORDS["trailing"]
    if ext == ".png":
        if not data.startswith(PNG_SIG):
            return "unreadable", WORDS["unreadable"]
        for kind, body in _png_chunks(data):
            if kind == b"IHDR" and len(body) >= 10:
                depth, ctype = body[8], body[9]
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
    metadata, and keeps every segment or chunk of the source; otherwise the plain words.
    A source with bytes after its picture's end is refused (a second guard: the scan and the
    job's own check both skip such files first)."""
    if trailing_bytes(src):
        return WORDS["trailing"]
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
        lost = _missing_in_order(_png_ancillary(src), _png_ancillary(out))
        if lost is not None:
            return (f"The PNG's {lost[0].decode('latin-1')} chunk was not kept, so the optimized file "
                    "was not used.")
    else:
        lost = _missing_in_order(_jpeg_segments(src), _jpeg_segments(out))
        if lost is not None:
            return (f"The JPEG's {_jpeg_label(*lost)} segment was not kept, so the optimized file "
                    "was not used.")
    return None
