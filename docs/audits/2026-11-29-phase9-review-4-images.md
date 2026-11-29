# Review: bfbe658 (second fix, open item A)

Scripts are in `/tmp/p9-review4/`: `probe_unit.py`, `test_e2e.py`, `probe_sigbus.py`, `probe_cost.py`, `probe_sbit.py`. No repo file was changed.

## Reproduced defects

**D1. Bytes before a JPEG's EOI are lost.** If bytes with no FF in them sit between the last scan and EOI, the walker counts them as scan data. libjpeg drops them.
- `junk (no FF) after entropy data, before EOI problem=None -> DONE ... *** PAYLOAD LOST ***`
- `E2E-1 ... status=done ... payload_in_file=False changed=True`
- Fix: headers alone can't settle this. `verify` should refuse any source that a strict decode reports "extraneous bytes" for (libjpeg warnings made fatal).

**D2. Data hidden inside a PNG is lost.**
- `IEND carrying a payload` → `DONE *** PAYLOAD LOST ***`, and `E2E-2 status=done`
- `IDAT with bytes after zlib end` and `extra IDAT after zlib end` → `PAYLOAD LOST`
- These were already there before this commit.
- Fix: in `problem`, treat an IEND whose length isn't 0 as `no_end`. In `verify`, refuse when `decompressobj` ends before the last IDAT byte.

**D3 (new). The mmap scan can crash the server.** If a picture is truncated while it is mapped, the server dies.
- `child returncode=-7 (-7 = SIGBUS)`
- The picture check doesn't skip recently changed files.
- Fix: read with `os.pread` instead of an mmap. A short read just gives `no_end`.

**D4. The header walk has no size limit.**
- A 24 MB file of empty chunks: `heap_peak=283.1 MB`, 14 s. Empty COM segments: 625 MB.
- Fix: `problem` should not keep every segment, and should give up past about 4096 segments.

**Minor:**
- Extra bytes in a CMYK file's Adobe APP14 segment are lost.
- Already there before this commit, and safe (the job fails, the file is untouched): an RGB PNG that oxipng reduces fails on `sBIT`/`bKGD`. Compare those chunks by meaning, as tRNS now is.

## Sound
- Skipped as they should be:
  - trailers after the end
  - junk between header segments or chunks
  - two pictures in one file
  - every truncation
- Trailer added after the scan → `http=409`. Trailer added during the job → skipped, trailer kept.
- Every ordinary case listed finishes `done`, and a COM after the first scan is kept.
- The walkers move forward on every step, so they can't loop forever. A 26 MB JPEG scans with a heap of 0 MB.
