"""PNG / JPEG optimization with identical pixels (plan §6.8).

The libraries (pyoxipng, mozjpeg-lossless-optimization, Pillow) are imported inside the
functions that use them, never at startup (idle RAM, SPEC §3.1)."""

from __future__ import annotations

import io
import struct

from mediamaster.compress import MAX_PIXELS

PNG_SIG = b"\x89PNG\r\n\x1a\n"
WORDS = {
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


def inspect(data: bytes, ext: str) -> tuple[str, str] | None:
    """(reason_code, words) when the image is left alone, else None. Cheap header checks
    first; then Pillow opens it (headers only) for the pixel count."""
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
    metadata; otherwise the plain words."""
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
    return None
