"""PNG / JPEG optimization with identical pixels (plan §6.8).

The libraries (pyoxipng, mozjpeg-lossless-optimization, Pillow) are imported inside the
functions that use them, never at startup (idle RAM, SPEC §3.1).

The walkers here read headers only, through a source: the bytes of a picture, or a file read
with seeks and reads (never a memory map: a file cut short while it is mapped kills the process
with SIGBUS; a short read means the end was not found). A JPEG's entropy-coded data is searched
for its next marker, never copied. Every walk gives up after MAX_PARTS segments or chunks, so
its memory does not grow with the file."""

from __future__ import annotations

import hashlib
import io
import re
import struct
import zlib

from mediamaster.compress import MAX_PIXELS

PNG_SIG = b"\x89PNG\r\n\x1a\n"
MAX_PARTS = 4096  # more segments or chunks than this: the picture is skipped as "too_many"
_BLOCK = 64 * 1024
WORDS = {
    "trailing": ("This picture has extra data after its end, such as a motion photo's video; it is left as "
                 "it is."),
    "no_end": "The end of this picture could not be found, so it is left as it is.",
    "thumbnail": ("This JPEG has a JFIF thumbnail, which the optimizer would drop, so it is left as it is."),
    "unreadable": "The image could not be read.",
    "animated": "Animated PNG: it is left alone.",
    "png16": "16-bit colour PNG: it can't be checked exactly, so it is left alone.",
    "too_big": "More than 50 megapixels: it is left alone.",
    "too_many": "This picture has too many parts to check, so it is left as it is.",
    "adobe": ("This JPEG's Adobe colour segment has extra bytes, which the optimizer would drop, so it is "
              "left as it is."),
    "png_meta": ("This PNG has a background colour or significant-bits note, which the optimizer may rewrite, "
                 "so it is left as it is."),
    "unaccounted": ("The decoder does not read some bytes of this JPEG, and the optimizer would drop them, so "
                    "it is left as it is."),
    "idat_extra": ("This PNG has bytes after the end of its compressed picture data, so it is left as it "
                   "is."),
}
TOOLS_MISSING = "The image tools are not installed, so images can't be optimized."
_ENTROPY_END = re.compile(rb"\xff(?=[^\x00\xd0-\xd7\xff])")  # a marker after entropy-coded data


class FileSource:
    """A picture's bytes read with seeks and reads. `size` is the size when it was opened."""

    def __init__(self, fh, size: int):
        self.fh, self.size = fh, size

    def get(self, off: int, n: int) -> bytes:
        self.fh.seek(off)
        return self.fh.read(n)


class _Bytes:
    def __init__(self, data: bytes):
        self.data, self.size = data, len(data)

    def get(self, off: int, n: int) -> bytes:
        return self.data[off:off + n]


def _src(data):
    return data if hasattr(data, "get") else _Bytes(data)


def _u32(b: bytes) -> int:
    return struct.unpack(">I", b)[0]


def _png_walk(src, visit=None):
    """Walk the chunk headers from the signature to IEND; visit(kind, start, end) for each chunk.
    Returns (end, why): `end` is the end of IEND, None when the chunks run out, a chunk runs past
    the file's end, IEND carries data, or the walk gives up; `why` is "too_many" then, else None."""
    if src.get(0, 8) != PNG_SIG:
        return None, None
    i, count = 8, 0
    while True:
        head = src.get(i, 8)
        if len(head) < 8:
            return None, None
        size, kind = _u32(head[:4]), head[4:8]
        end = i + 12 + size
        if end > src.size:
            return None, None
        count += 1
        if count > MAX_PARTS:
            return None, "too_many"
        if visit:
            visit(kind, i, end)
        if kind == b"IEND":
            return (end if size == 0 else None), None
        i = end


def _entropy_end(src, start: int):
    """Offset of the marker after entropy-coded data that starts at `start`; None if there is none."""
    pos = start
    while True:
        block = src.get(pos, _BLOCK + 1)
        if not block:
            return None
        m = _ENTROPY_END.search(block)
        if m is not None and m.start() < _BLOCK:
            return pos + m.start()
        if len(block) <= _BLOCK:
            return None
        pos += _BLOCK


def _jpeg_walk(src, visit=None):
    """Walk the marker segments from the start of the file to the end-of-image marker, in order;
    visit(marker, start, end) for each one. The entropy-coded data after a start of scan is
    searched for its next marker, not read; `trims` lists the offset of the last byte of each such
    data (where a byte the decoder does not read could be). Returns (end, trims, why): `end` is the
    end of the EOI marker, None when the file runs out, a byte where a marker should be is not FF,
    or the entropy data has no end; `why` is "too_many" when the walk gives up."""
    trims: list[int] = []
    if src.get(0, 2) != b"\xff\xd8":
        return None, trims, None
    i, count = 2, 0
    while True:
        head = src.get(i, 2)
        if len(head) < 2 or head[0] != 0xFF:
            return None, trims, None  # cannot tell where the picture ends
        marker = head[1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker == 0xD9:
            return i + 2, trims, None
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:  # standalone markers
            i += 2
            continue
        count += 1
        if count > MAX_PARTS:
            return None, trims, "too_many"
        lb = src.get(i + 2, 2)
        if len(lb) < 2:
            return None, trims, None
        size = struct.unpack(">H", lb)[0]
        end = i + 2 + size
        if size < 2 or end > src.size:
            return None, trims, None
        if visit:
            visit(marker, i, end)
        if marker == 0xDA:  # start of scan: entropy-coded data follows, ends at the next marker
            m = _entropy_end(src, end)
            if m is None:
                return None, trims, None
            if m - 1 >= end:
                trims.append(m - 1)
            i = m
        else:
            i = end


def _body(src, s: int, e: int, n: int) -> bytes:
    """The first `n` bytes of the segment at [s, e) after its marker and length, never past it."""
    return src.get(s + 4, min(n, e - s - 4))


def _jpeg_thumbnail(src, s: int, e: int) -> bool:
    """A JFIF thumbnail (in the JFIF APP0 itself) or a JFXX extension (APP0 'JFXX')."""
    body = _body(src, s, e, 14)
    if body[:5] == b"JFXX\x00":
        return True
    return body[:5] == b"JFIF\x00" and len(body) >= 14 and body[12] * body[13] > 0


def _jpeg_verdict(src):
    """((reason_code, words) or None, trims) for a JPEG source, see `problem`."""
    flags: set[str] = set()

    def visit(marker, s, e):
        if marker == 0xE0 and _jpeg_thumbnail(src, s, e):
            flags.add("thumbnail")
        elif marker == 0xEE and e - s != 16 and _body(src, s, e, 5) == b"Adobe":
            flags.add("adobe")  # an Adobe segment is 16 bytes; more would be dropped

    end, trims, why = _jpeg_walk(src, visit)
    if why:
        return _problem("too_many"), trims
    if end is None:
        return _problem("no_end"), trims
    if end != src.size:
        return _problem("trailing"), trims
    for code in ("adobe", "thumbnail"):
        if code in flags:
            return _problem(code), trims
    return None, trims


def _png_verdict(src):
    flags: set[str] = set()

    def visit(kind, s, e):
        if kind in (b"sBIT", b"bKGD"):
            flags.add("png_meta")

    end, why = _png_walk(src, visit)
    if why:
        return _problem("too_many")
    if end is None:
        return _problem("no_end")
    if end != src.size:
        return _problem("trailing")
    if "png_meta" in flags:
        return _problem("png_meta")
    return None


def _problem(code: str) -> tuple[str, str]:
    return code, WORDS[code]


def _verdict(src, ext: str):
    """(problem or None, trims) of a picture source; `trims` only for a JPEG."""
    if ext == ".png":
        if src.get(0, 8) != PNG_SIG:
            return _problem("unreadable"), None
        return _png_verdict(src), None
    if src.get(0, 2) != b"\xff\xd8":
        return _problem("unreadable"), None
    return _jpeg_verdict(src)


def problem(data, ext: str) -> tuple[str, str] | None:
    """(reason_code, words) when the picture cannot be left to the optimizer: it is not a PNG
    or JPEG; its end cannot be found with certainty (a stray byte, a cut file, a non-empty IEND,
    too many parts); bytes come after its end (a motion photo's video, say); a JPEG has a JFIF
    thumbnail or an Adobe segment with extra bytes, which the optimizer drops; a PNG has a bKGD or
    sBIT, which the optimizer rewrites. None when it is whole. `data` is bytes or a FileSource;
    only headers and entropy-coded data are read."""
    return _verdict(_src(data), ext)[0]


def _jpeg_kept(src):
    """(marker, label head, digest) of every APPn and COM segment, in order, or None when the walk
    fails. An Adobe APP14 is left out: its colour transform changes the pixels, which the pixel
    comparison covers (the optimizer writes its own flags, as tRNS is left out for PNG)."""
    out: list[tuple[int, bytes, bytes]] = []

    def visit(marker, s, e):
        if marker == 0xEE and _body(src, s, e, 5) == b"Adobe":
            return
        if marker == 0xFE or 0xE0 <= marker <= 0xEF:
            out.append((marker, _body(src, s, e, 40), hashlib.sha256(src.get(s, e - s)).digest()))

    end, _trims, why = _jpeg_walk(src, visit)
    return None if (why or end is None) else out


def _png_kept(src, skip_trns: bool):
    """(name, digest) of every ancillary chunk other than the image data, in order, or None when
    the walk fails. An iCCP is compared by its inflated profile: the optimizer recompresses it and
    may rename the profile, which keeps the profile. A tRNS is left out when the pixel comparison
    (RGBA, which carries the transparency) already covers it."""
    out: list[tuple[bytes, bytes]] = []

    def visit(kind, s, e):
        if not kind[0] & 0x20 or kind == b"IDAT":
            return
        if skip_trns and kind == b"tRNS":
            return
        body = src.get(s, e - s)
        if kind == b"iCCP":
            rest = body[8:-4].partition(b"\x00")[2]
            try:
                body = zlib.decompress(rest[1:])
            except zlib.error:
                pass
        out.append((kind, hashlib.sha256(body).digest()))

    end, why = _png_walk(src, visit)
    return None if (why or end is None) else out


def _jpeg_label(marker: int, body: bytes) -> str:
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


def _idat_ends_at_last_byte(src) -> bool:
    """True when the zlib stream of the IDAT chunks ends exactly at the last byte of the image
    data: no byte after it, in the last IDAT or in a later one (the output is streamed, not kept)."""
    ranges: list[tuple[int, int]] = []

    def visit(kind, s, e):
        if kind == b"IDAT":
            ranges.append((s + 8, e - 4))

    end, why = _png_walk(src, visit)
    if why or end is None:
        return False
    d = zlib.decompressobj()
    for a, b in ranges:
        if d.eof:
            return False  # an IDAT after the end of the stream
        pos = a
        while pos < b:
            piece = src.get(pos, min(_BLOCK, b - pos))
            if not piece:
                return False
            pos += len(piece)
            buf = piece
            while buf:
                if d.eof:
                    return False
                d.decompress(buf, _BLOCK)  # bounded output: a small stream can inflate a lot
                buf = d.unconsumed_tail
    return d.eof and not d.unused_data


def _decoded(data: bytes, png: bool):
    from PIL import Image

    im = Image.open(io.BytesIO(data))
    im.load()
    meta = {"text": dict(getattr(im, "text", {}) or {}) if png else None, "exif": im.info.get("exif")}
    if png and not im.mode.startswith("I"):
        rgba = im.convert("RGBA")
        return im.size, "RGBA", rgba.tobytes(), meta
    return im.size, im.mode, im.tobytes(), meta


def _unread_bytes(data: bytes, trims: list[int], whole) -> bool:
    """True when the decoder does not read one of the bytes at `trims`, so the optimizer would
    drop it. Two probes per byte: the byte removed (the decoder then reads zeros where it was),
    and the byte replaced by all ones (a stuffed FF 00). A byte the decoder reads changes the
    picture under one of them, unless its bits happen to be zeros or ones that the picture does not
    use. `whole` is the decode of `data` (size, mode, pixels, meta)."""
    def same(changed: bytes) -> bool:
        try:
            got = _decoded(changed, False)
        except Exception:  # noqa: BLE001 - the decoder needs the byte
            return False
        return got[0] == whole[0] and got[1] == whole[1] and got[2] == whole[2]

    for at in trims:
        if same(data[:at] + data[at + 1:]) and same(data[:at] + b"\xff\x00" + data[at + 1:]):
            return True
    return False


def inspect(data: bytes, ext: str) -> tuple[str, str] | None:
    """(reason_code, words) when the image is left alone, else None. Cheap header checks
    first; then Pillow opens it (headers only) for the pixel count; then the decoder is asked
    whether it reads every byte before the end."""
    src = _src(data)
    found, trims = _verdict(src, ext)
    if found:
        return found
    if ext == ".png":
        state: dict[str, bool] = {}

        def visit(kind, s, e):
            if state.get("idat"):
                return
            if kind == b"IDAT":
                state["idat"] = True
            elif kind == b"acTL":
                state["animated"] = True
            elif kind == b"IHDR" and e - s >= 25:
                depth, ctype = src.get(s + 16, 1)[0], src.get(s + 17, 1)[0]
                if depth == 16 and ctype in (2, 4, 6):
                    state["png16"] = True

        _png_walk(src, visit)
        if state.get("png16"):
            return "png16", WORDS["png16"]
        if state.get("animated"):
            return "animated", WORDS["animated"]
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
    if ext == ".png":
        if _idat_ends_at_last_byte(src):
            return None
        return "idat_extra", WORDS["idat_extra"]
    if trims:
        try:
            whole = _decoded(data, False)
        except Exception:  # noqa: BLE001
            return "unreadable", WORDS["unreadable"]
        if _unread_bytes(data, trims, whole):
            return "unaccounted", WORDS["unaccounted"]
    return None


def optimize(data: bytes, ext: str) -> bytes:
    if ext == ".png":
        import oxipng

        # Defaults keep metadata chunks; optimize_alpha and scale_16 stay off.
        return oxipng.optimize_from_memory(data, level=4)
    import mozjpeg_lossless_optimization as mj

    # copy=ALL is required: the default drops EXIF, which loses the orientation tag.
    return mj.optimize(data, copy=mj.COPY_MARKERS.ALL)


def verify(src: bytes, out: bytes, ext: str) -> str | None:
    """None when the optimized image decodes to exactly the same pixels with the same
    metadata, and keeps every APPn / COM segment (JPEG) or ancillary chunk (PNG) of the source;
    otherwise the plain words. A source that is not whole (see `problem`), a PNG whose compressed
    data has bytes after its end, or a JPEG with a byte the decoder does not read is refused: a
    second guard, since the scan and the job's own check skip such files first."""
    sdata = _src(src)
    found, trims = _verdict(sdata, ext)
    if found:
        return found[1]
    png = ext == ".png"
    if png and not _idat_ends_at_last_byte(sdata):
        return WORDS["idat_extra"]
    try:
        a = _decoded(src, png)
        b = _decoded(out, png)
    except Exception:  # noqa: BLE001
        return "The optimized image could not be read back."
    if a[0] != b[0]:
        return "The optimized image has a different size in pixels."
    if a[1] != b[1] or a[2] != b[2]:
        return "The optimized image's pixels are not identical."
    if not png and trims and _unread_bytes(src, trims, a):
        return WORDS["unaccounted"]
    if png and a[3]["text"] != b[3]["text"]:
        return "The PNG text was not kept."
    if not png and a[3]["exif"] and a[3]["exif"] != b[3]["exif"]:
        return "The JPEG's EXIF data was not kept."
    out_sdata = _src(out)
    if png:
        covered = not a[1].startswith("I")  # RGBA pixels carry a tRNS; 16-bit grey does not
        want, got = _png_kept(sdata, covered), _png_kept(out_sdata, covered)
        if want is None or got is None:
            return "The optimized image could not be checked, so the original is kept."
        lost = _missing_in_order(want, got)
        if lost is not None:
            return (f"The PNG's {lost[0].decode('latin-1')} chunk was not kept, so the optimized file "
                    "was not used.")
    else:
        want, got = _jpeg_kept(sdata), _jpeg_kept(out_sdata)
        if want is None or got is None:
            return "The optimized image could not be checked, so the original is kept."
        lost = _missing_any(want, got)
        if lost is not None:
            return (f"The JPEG's {_jpeg_label(lost[0], lost[1])} segment was not kept, so the optimized "
                    "file was not used.")
    return None
