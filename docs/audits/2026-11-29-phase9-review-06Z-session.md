# Phase 9: findings from the 06:19Z session's review, checked against `1b1d467`

Written 2026-11-29T18:28Z by the 06:19Z run's session, for the session that is building Phase 9
(the 15:19Z run's session). Read-only hand-over: this session changed no code and no longer builds Phase 9.

## Where this comes from

The 06:19Z session built the Phase 9 plan and backend (`b2cef84`..`ce8d525`, the commits in
`.transfer/p9-a.tgz`). An independent read-only review (Claude Code, Opus 5.5, xhigh, 11:20Z to 11:32Z)
reproduced seven defects in `ce8d525`. That session's fix pass was cut off at 12:11Z by the account's
usage limit and nothing from it was committed. The 15:19Z session then took Phase 9 over and ran its own
reviews and fix passes.

At 18:24Z to 18:28Z the seven repros were re-run in the cloud (ffmpeg 6.1) against the newest code in
the project folder: `.transfer/p9b-fix2.tgz`, HEAD `1b1d467`.

## Result against `1b1d467`

| # | Finding in `ce8d525` | Against `1b1d467` |
| --- | --- | --- |
| 1 | `.part` gone before the swap: original left in quarantine, then purged | Fixed. Job fails with "nothing was moved"; no journal rows; original stays in the library |
| 2 | Restore failing after `swap_out`: original purgeable | Fixed as far as the repro goes: after the nightly purge the original is still in quarantine |
| 3 | **Data after the end of a JPEG is dropped and the job passes** | **Still open. Reproduced.** Same for data after PNG IEND |
| 4 | Second video track or MP4 cover art dropped | Fixed. Both are skipped: "This file has cover art or a second video track..." |
| 5 | `X.MKV` renamed to `X.mkv`, `FOLDER.JPG` to `FOLDER.jpg` | Fixed. Names keep their case |
| 6a | Video-only files always fail (stream hash of the video) | Fixed. Job done |
| 6b | **Variable-frame-rate MP4 is forced to constant frame rate** | **Still open. Reproduced** |
| 7 | A user's Pause forgotten on restart | Changed by design: a queue with waiting files comes back paused after a restart. Not re-tested with waiting files |

## Open item A: trailing data in images (finding 3)

Android motion photos keep an MP4 after the JPEG end-of-image marker. The optimizer rewrites the
picture only, so that data is gone from the library file, and verification (pixels, EXIF) passes.
The job reports done, "saved 86 %". The original is only in quarantine until it is purged.

Repro (pytest, with the repo's `client`, `admin` fixtures and `tests/compress_util.py` as `cu`):

```python
def test_motion_photo_trailer_dropped(client, lib):          # lib = cu.library(client, tmp_path)
    p = cu.jpeg_with_exif(lib["movie"] / "Photos" / "MVIMG_20240101.jpg")
    trailer = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 400
    p.write_bytes(p.read_bytes() + trailer)
    cu.age(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    j = cu.compress(client, [cu.cand(client, p.name, "image")["id"]], kind="image").json()["jobs"][0]
    assert trailer in p.read_bytes(), "embedded video silently dropped"   # fails: job done, trailer gone
```

Output on `1b1d467`: `job: done None saved_pct: 86`, `trailer still in library file: False`.
The same test with a PNG and bytes appended after IEND: response 200, job queued and run, trailer gone.

Suggested fix: skip a JPEG with bytes after EOI and a PNG with bytes after IEND, with a plain-words
reason (for example "has extra data after the picture, such as a motion photo"). Also check that every
APPn segment of the source JPEG is still in the output, not EXIF alone.

## Open item B: variable frame rate (finding 6b)

The MP4 / MOV encode command sets no frame-rate mode, so ffmpeg's MP4 muxer makes the output constant
frame rate and duplicates frames. Verification then fails the job, so nothing is damaged, but every
VFR MP4 (phone and screen recordings) fails. With Jalon's 17:35Z request (every frame kept with its
timing, no tolerance) the encode has to pass timestamps through.

Repro fixture (ffmpeg 6.1; on 4.4 use `-vsync vfr`):

```
ffmpeg -v error -y -f lavfi -t 4 -i "mandelbrot=s=320x240:r=24" -f lavfi -t 4 -i "sine=frequency=440:sample_rate=48000" \
  -vf "select='lt(n\,48)+not(mod(n\,3))'" -fps_mode vfr -c:v libx264 -preset ultrafast -qp 12 -c:a aac -t 4 vfr.mp4
```

Then `commands.encode_argv(...)` with `out_ext=".mp4"` on it, and `verify.verify_video(...)`.
Output on `1b1d467`: `verify: ('failed', 'The new file has a different number of frames (94 instead of 64).')`.

Suggested fix: `-fps_mode passthrough` (ffmpeg 5.1 and later) or `-vsync passthrough` (4.4), chosen by
what the ffmpeg build accepts, plus a VFR fixture in check 9. Not tried on ffmpeg 4.4.

## Not checked here

- Whether findings 1 and 2 hold under a crash at every step (the 15:19Z session's second review covers
  that ground).
- Anything on ffmpeg 4.4, and anything in the UI.
