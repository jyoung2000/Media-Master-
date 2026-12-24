"""Render the 'info card' used as the embed preview image (og:image).

Slightly blurred video frame (fallback to a still or backdrop) on the right, poster on the left,
then a compact title, genre tags and rating. Only the background is fitted to 16:9.
"""
import re
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import accent, config

FONT_SETS = [
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
]
CJK_SET = ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
CJK_RE = re.compile(r"[぀-ヿ㐀-鿿가-힯＀-￯]")


def _font(size: int, bold: bool = False, text: str = "") -> ImageFont.FreeTypeFont:
    paths = [CJK_SET] if CJK_RE.search(text or "") else []
    for pair in paths + FONT_SETS:
        try:
            return ImageFont.truetype(pair[1 if bold else 0], size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int, max_lines: int) -> list[str]:
    if max_lines <= 0:
        return []
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    used = sum(len(l.split()) for l in lines)
    if used < len(words) and lines:
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last.rstrip(",.;:") + "…"
    for i, line in enumerate(lines):
        if draw.textlength(line, font=font) > width:
            line = line[:120]
            while line and draw.textlength(line + "…", font=font) > width:
                line = line[:-1]
            lines[i] = line + "…"
    return lines


def picture(source: Image.Image, size=config.THUMB_SIZE) -> Image.Image:
    """Fill a 16:9 thumbnail from the visible picture, including hard-matted video."""
    rgb = source.convert("RGB")
    width, height = rgb.size
    # Sampling the middle 80% of each row/column ignores noisy corners. Require
    # a near-black margin on BOTH opposite edges before trimming either side.
    small = rgb.convert("L").resize((320, 180), Image.Resampling.BOX)

    def inset(axis: int) -> int:
        image = small if axis == 0 else small.transpose(Image.Transpose.TRANSPOSE)
        w, h = image.size
        inner = image.crop((0, h // 10, w, h - h // 10))
        mask = inner.point(lambda v: 255 if v > 27 else 0)
        active = mask.resize((w, 1), Image.Resampling.BOX).point(lambda v: 255 if v >= 10 else 0)
        bounds = active.getbbox()
        if not bounds:
            return 0
        left, right = bounds[0], w - bounds[2]
        if min(left, right) < 2 or abs(left - right) > max(4, w * .025):
            return 0
        # Trim one more sample for the transition between matte and picture.
        return min(min(left, right) + 1, w // 3)

    dx, dy = round(inset(0) * width / 320), round(inset(1) * height / 180)
    if width - 2 * dx > 0 and height - 2 * dy > 0:
        rgb = rgb.crop((dx, dy, width - dx, height - dy))
    return rgb.resize(size, Image.Resampling.LANCZOS)


def _quality_badge(draw, label: str, left: int, top: int) -> int:
    # The container ships regular and bold faces. Thin regular strokes by a
    # fraction of a pixel before downsampling so the digits stay smooth.
    scale = 3
    face = _font(34 * scale)
    width = round(draw.textlength(label, font=face) / scale) + 36
    mask = Image.new("L", (width * scale, 56 * scale))
    ImageDraw.Draw(mask).text((mask.width // 2, 27 * scale), label, font=face, fill=255, anchor="mm")
    mask = mask.filter(ImageFilter.MinFilter(3)).resize((width, 56), Image.Resampling.LANCZOS)
    # Blend a soft 45% black backing into the scene, keeping the letters crisp.
    backing = Image.new("L", (width + 8, 56 + 8))
    ImageDraw.Draw(backing).rounded_rectangle((4, 4, width + 4, 60), 12, fill=115)
    draw.bitmap((left - 4, top - 4), backing.filter(ImageFilter.GaussianBlur(1.4)), fill="black")
    draw.bitmap((left, top), mask, fill="white")
    return left + width


def video_frame(out: Path, label: str = "") -> None:
    tmp = out / "frame-16x9.part.jpg"
    with Image.open(out / "thumb.jpg") as source:
        frame = picture(source)
        if label:
            _quality_badge(ImageDraw.Draw(frame), label, 56, 26)
        frame.save(tmp, "JPEG", quality=91)
    tmp.replace(out / config.VIDEO_THUMB)


def _title_lines(draw, title: str, width: int):
    # Leave the centre of the artwork clear for the client's play control.
    for size in range(88, 43, -4):
        font = _font(size, True, title)
        lines = title.split("\n")
        if len(lines) == 1 or any(draw.textlength(line, font=font) > width for line in lines):
            lines = _wrap(draw, title.replace("\n", " · "), font, width, 2)
        if len(lines) == 2 and size > 64:
            continue
        if not any(line.endswith("…") for line in lines):
            break
    return font, lines


def _tint(theme: str, amount: float) -> tuple[int, ...]:
    return tuple(round(base + (channel - base) * amount)
                 for base, channel in zip((10, 18, 23), bytes.fromhex(theme[1:])))


def _genre_tags(draw, genres: list, x: int, y: int, width: int, theme: str) -> None:
    labels = list(dict.fromkeys(str(g).strip() for g in genres if g and str(g).strip()))[:3]
    if not labels:
        return
    for size in (36, 34, 32):
        font = _font(size, False, " ".join(labels))
        lengths = [round(draw.textlength(g, font=font)) + 38 for g in labels]
        if sum(lengths) + 14 * (len(labels) - 1) <= width:
            break
    right = x + width
    for label, length in zip(labels, lengths):
        if x + length > right:
            if right - x < 150:
                break
            label = _wrap(draw, label, font, right - x - 38, 1)[0]
            length = round(draw.textlength(label, font=font)) + 38
        draw.rounded_rectangle((x, y, x + length, y + 62), radius=16,
                               fill=_tint(theme, .14), outline=_tint(theme, .45), width=2)
        draw.text((x + length // 2, y + 30), label, font=font, anchor="mm", fill="#f6f9ff")
        x += length + 14


def resolution(width: int | None, height: int | None) -> str:
    """Display actual delivered pixels, including cinema crops and portrait video."""
    if not width or not height:
        return ""
    return f"{min(width, height)}p"


def render(m: dict, out: Path, frame: Path | None, theme: str) -> tuple[int, int]:
    W, H = config.THUMB_SIZE
    bg_src = next((p for p in (frame, out / "meta_still.jpg", out / "meta_backdrop.jpg") if p and p.is_file()), None)
    shade = Image.new("RGB", (W, H), (3, 21, 17))
    canvas = shade.copy()
    poster = out / "meta_poster.jpg"
    pad = 56
    has_poster = poster.is_file()
    quality = m.get("quality_label")
    x = round(W * .382) if has_poster else 72
    width = W - x - pad
    is_tv = m.get("type") in ("episode", "tv", "series")
    title = " ".join((m.get("title") or "").split())
    show = " ".join((m.get("show") or "").split())
    if is_tv and show and show != title:
        title = "\n".join(filter(None, (show, title)))
    font, lines = _title_lines(ImageDraw.Draw(canvas), title, width)
    if bg_src:
        with Image.open(bg_src) as source:
            bg = source.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
        # Shade only behind the actual text. Keep the open right side sharp
        # so a face beyond the end of a short title remains visible.
        mask = Image.new("L", (W, H), 0)
        pen = ImageDraw.Draw(mask)
        pen.rectangle((0, 0, x + 386, 164), fill=255)
        for i, line in enumerate(lines):
            top = 150 + i * (font.size + 6)
            pen.rectangle((0, top - 64, x + round(pen.textlength(line, font=font)) + 48,
                           top + font.size + 42), fill=255)
        if m.get("rating") is not None:
            pen.rectangle((0, 399, x + 494, 566), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(50))
        base = Image.composite(bg.filter(ImageFilter.GaussianBlur(1.15)), bg, mask)
        fade = Image.linear_gradient("L").resize((W, H)).point(lambda v: round(max(0, v - 173) * 1.8))
        shade_mask = ImageChops.lighter(fade, mask.point(lambda v: 32 + round(v * .68)))
        canvas = Image.composite(shade, base, shade_mask)

    if has_poster:
        pw = x - pad * 2
        ph = pw * 3 // 2
        # Reserve the badge and a gap above the poster without cropping the artwork.
        top = H - ph - pad if quality else (H - ph) // 2
        with Image.open(poster) as source:
            cover = ImageOps.fit(source.convert("RGB"), (pw, ph), Image.Resampling.LANCZOS)
        mask = Image.new("L", (pw, ph))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), 23, fill=255)
        shadow = Image.new("L", (W, H))
        shadow.paste(mask, (pad, top + 9))
        canvas = Image.composite(Image.new("RGB", (W, H), (1, 9, 7)), canvas,
                                 shadow.filter(ImageFilter.GaussianBlur(18)))
        canvas.paste(cover, (pad, top), mask)

    draw = ImageDraw.Draw(canvas)
    badge_x = x
    if quality:
        if has_poster:
            _quality_badge(draw, quality, pad, top - 73)
        else:
            badge_x = _quality_badge(draw, quality, x, 64) + 26
    badge = "TV" if is_tv else "MOVIE"
    badge_font = _font(36, True)
    badge_w = round(draw.textlength(badge, font=badge_font)) + 48
    draw.rounded_rectangle((badge_x, 62, badge_x + badge_w, 122), 14, fill=theme)
    draw.text((badge_x + badge_w // 2, 91), badge, font=badge_font, fill=accent.ink(theme), anchor="mm")
    end = badge_x + badge_w
    if m.get("year"):
        year = str(m["year"])
        year_font = _font(44, True)
        draw.text((end + 26, 91), year, font=year_font, fill="#ebfaf3", anchor="lm")

    for i, line in enumerate(lines):
        draw.text((x - 3, 150 + i * (font.size + 6)), line, font=font, fill="white",
                  anchor="lt", stroke_width=2, stroke_fill="#081c16")

    if m.get("rating") is not None:
        rating = f"{m['rating']:.1f}"
        number = _font(64, True)
        draw.text((x, 483), "★", font=number, fill="#ffda63", anchor="lm")
        sx = x + round(draw.textlength("★", font=number)) + 16
        draw.text((sx, 483), rating, font=number, fill="#ffffff", anchor="lm")
        sx += round(draw.textlength(rating, font=number)) + 10
        source = m.get("rating_source")
        draw.text((sx, 488), "/10" + (f"  {source}" if source else ""),
                  font=_font(40, True), fill="#e0f5ed", anchor="lm")
    _genre_tags(draw, m.get("genres") or [], x, 553 if m.get("rating") is not None else 475, width, theme)
    tmp = out / "card.part.jpg"
    canvas.save(tmp, "JPEG", quality=91, optimize=True)
    tmp.replace(out / "card.jpg")
    return W, H
