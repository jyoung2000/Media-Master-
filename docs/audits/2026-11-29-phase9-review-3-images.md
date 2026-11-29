# Review: open item A fix (2947f6d, f2865b4, 7efacb8)

Scripts: `/tmp/p9-review3/probe1.py`, `probe2.py`, `probe3.py`, `test_e2e.py`. No repo file changed.

## Reproduced defects

**D1: a trailer is still dropped when the JPEG walk gives up (the check passes when it can't tell).**
`content_end` returns None when a byte between header segments isn't `FF` (`images.py`, the `while ... data[i] == 0xFF` loop). `trailing_bytes` then reports 0. Pillow and mozjpeg both skip the stray byte, so the job goes through.
- `probe1.py`: `junk byte between segments + trailer  end=None len=1034 trail=0 -> DONE (in 1034 out 533, trailer kept=False)`
- `test_e2e.py`: `E2E-1 status=done error=None trailer_still_in_file=False changed=True`

The original goes to quarantine and is later purged, so the video is lost.
**Smallest fix:** stop when the end can't be found. In `inspect` and `verify`, if `content_end(data)` is None, skip or refuse; if it is not `len(data)`, refuse.

**D2: ordinary palette PNGs with tRNS (pngquant/TinyPNG output, clear logos) now always fail.**
oxipng rewrites tRNS when it reorders or trims the palette. The pixels are identical, but the byte comparison still refuses the result.
- `probe2.py`: `palette PNG with tRNS (pngquant-style) -> failed: The PNG's tRNS chunk was not kept`
- `test_e2e.py`: `E2E-2 status=failed`

**Smallest fix:** leave tRNS out of `_png_ancillary`. The RGBA pixel comparison already covers it.

## Suspicions (they fail safely, but they are false fails)
- A JPEG whose EXIF comes before its JFIF segment fails with "APP0 not kept". libjpeg writes JFIF first and the order check is strict.
- A JFIF segment holding a thumbnail fails.
- A CMYK JPEG with Photoshop's Adobe APP14 flags fails: libjpeg writes its own APP14.
- `_jpeg_segments` ignores APPn segments after the first SOS.
- A PNG cut inside IEND gives `trail=-2` and the message "extra data after its end": safe, but the wording is wrong.

## Sound
- Each of these is caught or skipped:
  - trailer after JPEG EOI or PNG IEND
  - EXIF thumbnail with its own FF D9
  - progressive JPEG
  - restart markers
  - fill FF bytes
  - two pictures (MPF), skipped as trailing
  - bad CRC (oxipng error, so failed)
  - APNG
  - truncated files
  - files of 0 to 6 bytes
- No crash and no endless loop.
- The stale scan is covered: the job re-reads the file and calls `inspect`, and the swap compares the file's signature.
- The ordinary set passes: camera EXIF with thumbnail, JFIF, ICC, XMP+COM, Adobe APP14 on YCbCr; PNG tEXt, gAMA, pHYs, tIME, sBIT, bKGD.
- Comparing iCCP by profile content is sound. oxipng renames `'ICC Profile'` to `'icc'` and keeps the profile byte for byte. With default options it does not replace an sRGB profile with an sRGB chunk.

## Cost (Q4)
`scan._trailing_of` reads the whole file with `fh.read()`. On a 200 MB PNG that is a 200 MB peak (`probe3.py`).
- Only one file is in memory at a time, and the result is kept in facts, so an unchanged file is not read again.
- But the first scan of thousands of posters reads every byte, inside the scan thread.
- File size is not capped.

**Fix:** pass an `mmap` (change the `startswith` calls to slice compares). For PNG, walk the chunk headers with seeks instead.
