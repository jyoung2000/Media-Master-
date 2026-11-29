# mediaMaster: Compress feature (Phase 9) - Claude Code prompt

Run in `D:\mediaMaster`. Add a Compress feature that shrinks video files by re-encoding
only the video track, fast enough for an i7 Unraid box, with output Plex, Kodi and
Jellyfin all play. It also optimizes PNG and JPEG images with no pixel change at all.

## 0. Read first, then stop reading

1. `session-notes.md` (build environment, phase log). It overrides this prompt where they differ.
2. In `SPEC.md`, grep for and read only the sections on: quarantine, History/revert,
   Preview (dry-run), Settings, and how background jobs/workers are run.
3. Reuse those mechanisms. Do not build a second quarantine, history or settings store.

Existing project rules still apply: commit locally only, never read or touch real media,
generated fixtures only, Preview is on by default.

## 1. Framing (do not label this "lossless" in the UI)

There is no lossless format that makes already-compressed video smaller. Measured on a
synthetic 720p H.264 test clip (8.7 MB):

| Output | Size | vs. source |
| --- | --- | --- |
| FFV1 (lossless) | 58.7 MB | 6.7x bigger |
| H.265 lossless | 41.9 MB | 4.8x bigger |
| H.265 CRF 21, 10-bit | 5.7 MB | 34% smaller |

So the feature is: **video re-encoded at near-transparent quality; audio, subtitles,
attachments and chapters copied bit-for-bit** (that part is truly lossless and is proven
per file by stream hash). UI label: "Compress video (audio and subtitles untouched)".

Images are different: PNG and JPEG can be made smaller with **zero** pixel change
(section 5a). That part may be labelled lossless. UI label: "Optimize images (lossless)".

## 2. Scope (v1)

Formats handled:

| Input | Result |
| --- | --- |
| `.mkv` | `.mkv`, same name |
| `.mp4`, `.m4v` | same container, same name |
| `.mov` | `.mov`, same name |
| `.avi`, `.wmv`, `.flv` | `.mkv` (these containers cannot hold HEVC): same name, new extension |
| `.webm` with VP8 | `.mkv`: same name, new extension |
| `.webm` with VP9 or AV1 | skipped: already efficient |
| `.png`, `.jpg`, `.jpeg` | optimized in place, same format and name (section 5a) |
| `.heic`, `.heif` | recognized and skipped: an image format that is already HEVC-compressed, so there is nothing to gain without losing quality |

- Keeping the name, and the container wherever it can hold HEVC, lets Plex/Kodi/Jellyfin
  keep their match. Any other extension is listed as "unsupported".
- Default codec: HEVC 10-bit (Main10). AV1 is opt-in and only offered when the probe finds
  a working AV1 encoder.
- Skipped, with the reason shown: video already `hevc`/`av1`/`vp9`; HDR or Dolby Vision
  (`color_transfer` in `smpte2084`, `arib-std-b67`, or a DOVI side-data record); interlaced;
  no real video stream; modified in the last 15 minutes; previously "not worth it" or failed
  with unchanged size+mtime.

## 3. Encoder selection (the speed part)

At startup, and on a "Re-detect" button, probe each candidate with a real 1-second encode
and use the first that exits 0:

`ffmpeg -v error -f lavfi -i testsrc2=s=1280x720:r=24:d=1 <video args> -f null -`

| Order | Encoder | Video args (Q = quality value) |
| --- | --- | --- |
| 1 | Intel Quick Sync, 10-bit | `-c:v hevc_qsv -preset slow -global_quality Q -pix_fmt p010le -profile:v main10` |
| 2 | Intel Quick Sync, 8-bit | `-c:v hevc_qsv -preset slow -global_quality Q -pix_fmt nv12` |
| 3 | Quick Sync constant-QP | as 1 or 2 but `-q:v Q` instead of `-global_quality Q` |
| 4 | NVIDIA | `-c:v hevc_nvenc -preset p7 -tune hq -rc vbr -cq Q -b:v 0 -spatial-aq 1 -temporal-aq 1 -rc-lookahead 32 -pix_fmt p010le` |
| 5 | CPU fallback | `-c:v libx265 -preset fast -crf Q -pix_fmt yuv420p10le -x265-params log-level=error` |

- Decode in software, encode in hardware (`hevc_qsv` accepts `nv12`/`p010le` system frames
  directly). Do not build a full hardware decode pipeline in v1.
- Quality-based rate control only. Never a bitrate target.
- MP4/M4V/MOV outputs add `-tag:v hvc1 -movflags +faststart`.
- When rung 5 is chosen, show "CPU mode: slow" in the UI.
- AV1 (opt-in): `av1_qsv` then `libsvtav1 -preset 6 -crf Q -pix_fmt yuv420p10le`, same probe.

Quality presets. Starting values only, to be tuned with the Test button (section 5):

| Preset | hevc_qsv | hevc_nvenc | libx265 | libsvtav1 |
| --- | --- | --- | --- | --- |
| Transparent (default) | 20 | 22 | 19 | 24 |
| Balanced | 23 | 24 | 21 | 27 |
| Smaller | 26 | 27 | 24 | 31 |

## 4. Stream mapping (verified, keep exactly)

MKV:
```
-map 0:V:0 -map 0:a? -map 0:s? -map 0:t? -map_metadata 0 -map_chapters 0
<video args> -c:a copy -c:s copy -c:t copy -f matroska
```
MP4/M4V:
```
-map 0:V:0 -map 0:a? -map 0:s? -map_metadata 0 -map_chapters 0
<video args> -c:a copy -c:s copy -movflags +faststart -f mp4
```
MOV: the MP4 form with `-f mov` (the muxer rebuilds the timecode track).

AVI, WMV, FLV and VP8 WebM to MKV: the MKV form, with `-fflags +genpts` before `-i`
(AVI carries no timestamps). Audio is still copied, so MP3, WMA, Vorbis and PCM stay
bit-identical, and WebVTT subtitles copy into MKV as they are.

`0:V:0` (capital V) skips cover art. Do not use `-map 0`: MP4 chapter/timecode data
tracks break the muxer. Chapters still carry over through `-map_chapters`.

Verified here with ffmpeg 6.1 + libx265/libsvtav1 on fixtures (MP4: AAC + AC3, two
mov_text tracks, chapters; MKV: AAC + AC3 5.1, ASS + SRT, font attachment, chapters):
track order, codecs, languages, titles, default/forced flags, attachment, chapter count
and video frame count all unchanged; audio and subtitle stream hashes identical.

Also verified on generated AVI (Xvid + MP3), WMV (WMV2 + WMA), FLV (FLV1 + MP3), WebM
(VP8 + Vorbis + WebVTT) and MOV (H.264 + PCM + timecode) fixtures: frame count unchanged,
audio and subtitle stream hashes identical after conversion.

## 5. Flow

1. **Scan** (allowed in Preview): ffprobe candidates, show codec, resolution, size, video
   bitrate and a rough saving estimate. No encoding.
2. **Test** (per file or selection): encode three 20-second samples (at 10%, 50%, 85%)
   with the chosen preset, report measured fps and extrapolated saving. If the ffmpeg build
   has `libvmaf`, also report VMAF for the samples; if not, hide that column.
3. **Queue**: one job at a time. Per job:
   1. Free-space guard: free space on the source's filesystem >= source size, else pause the queue.
   2. Encode to `<name>.<ext>.part` in the **same directory** as the source (keeps the swap a
      rename on the same disk; nothing media-sized goes to appdata, cache or /tmp).
      Parse `-progress pipe:1` for fps and ETA.
   3. Verify, all must pass:
      - same audio/subtitle/attachment layout: type, codec, channels, language, default, forced
      - same chapter count; duration within max(2 s, 1%); video frame count within 1%
        (`ffprobe -count_packets -select_streams V:0`)
      - audio + subtitle stream hashes equal:
        `ffmpeg -v error -i F -map 0:a? -map 0:s? -c copy -f streamhash -hash md5 -` (setting, default on)
      - output at least `min_saving` % smaller
   4. Fail or not-enough-saving: delete the `.part`, original untouched, record the reason,
      do not retry until the file changes.
   5. Pass: original goes to the existing quarantine, the new file takes the original's
      name (with `.mkv` where section 2 says the container changes), and the change is
      written to History. Restore removes the new file and puts the original back at its
      original path, extension included.
4. **History**: one entry per queue run, with per-file restore while the original is still
   in quarantine. A big run must not push other changes out of the revertible window.
5. **Reclaim**: space is only freed when quarantined originals are purged. Setting
   `keep_originals_days` (default 7; 0 = purge after verify; -1 = manual). Show
   "reclaimable" and "reclaimed" totals, and a "Purge now" button with a confirm.
6. Restart safety: on startup, `running` jobs go back to `queued` and stray `.part` files
   from this feature are removed.
7. Preview on: Scan and Test only. Nothing is queued, swapped or purged.

Optional, off by default (the only truly lossless saver): "Remove audio tracks not in
[languages]". Stream copy for what is kept. Goes through the same verify, quarantine and
History path.

## 5a. Images (truly lossless)

- PNG: `oxipng.optimize_from_memory(data, level=4)` (PyPI `pyoxipng`). Leave `optimize_alpha`
  and `scale_16` off. Default settings keep metadata chunks. Skip animated PNG (it has an
  `acTL` chunk).
- JPEG: `mozjpeg_lossless_optimization.optimize(data, copy=COPY_MARKERS.ALL)` (PyPI
  `mozjpeg-lossless-optimization`). `copy=ALL` is required: the default drops EXIF, which
  loses the orientation tag.
- Verify with Pillow before swapping: same dimensions and identical decoded pixels
  (compare as RGBA for PNG; do not down-convert 16-bit PNGs for the comparison), and for
  JPEG the EXIF block is still there when the source had one.
- Keep only if at least `image_min_saving` % smaller (default 3). Same `.part`, verify,
  quarantine, swap and History path as video. Same name, same format.
- Images are small: run them in a small worker pool, separate from the one-at-a-time
  video queue.
- Scope: image files inside the user's chosen media folders (posters, fanart, thumbnails).

Measured on generated test images: PNG 26% to 67% smaller, JPEG about 10% smaller, pixels
identical in every case, EXIF and PNG text chunks kept. Real artwork will vary.

## 6. API, data, UI

- `compress_jobs`: id, kind (video, image), path, out_path, status (queued, running, verifying, done, failed, skipped,
  not_worth_it), encoder, preset, src_codec, src_bytes, out_bytes, src_mtime, fps,
  started_at, finished_at, error, history ref.
- Endpoints: `GET /api/compress/capabilities` (probe result), `POST /scan`,
  `GET /candidates`, `POST /test`, `POST /jobs`, `GET /jobs`, `POST /pause`, `/resume`,
  `/cancel`. Settings go in the existing settings store and page.
- UI: a Compress page in the existing layout, with Videos and Images tabs. Candidates table with multi-select, preset
  picker, Test and Compress buttons, a queue panel (current file, fps, ETA, pause), totals
  (reclaimable, reclaimed), detected encoder shown in plain words.
- Settings: codec (HEVC | AV1 when available), preset, min_saving (10), run window
  (default always), verify hashes (on), keep_originals_days (7), skip HDR (on), optimize images (on),
  image_min_saving (3).

## 7. Docker / Unraid

- The image's ffmpeg must include `hevc_qsv`, `libx265`, `libsvtav1` and Intel's media
  driver. `jellyfin-ffmpeg` is the suggested build since Jellyfin already runs on the same
  box; any build that passes the probe is acceptable.
- Document for the Unraid template: `--device /dev/dri:/dev/dri`, and media mounted read-write.
- Python dependencies for images: `pyoxipng`, `mozjpeg-lossless-optimization`, `Pillow`.

## 8. Checks (generated fixtures only)

Fixtures: build with ffmpeg lavfi (`mandelbrot` + light `noise` video, `sine` audio,
small `.srt`/`.ass` files, an ffmetadata chapter file, any font as attachment). Use names
with brackets, spaces and non-ASCII characters.

1. MP4 fixture and MKV fixture: after a job, every item in 5.3.3 holds, the file is at its
   original path, the original is in quarantine, History has the entry.
2. Restore from History returns a byte-identical original (sha256) and removes the new file.
3. Already-HEVC fixture and a fixture tagged `-color_trc smpte2084` are skipped with reasons.
4. `min_saving=99`: output discarded, original untouched, status not_worth_it, not retried on rescan.
5. Kill ffmpeg mid-job: `.part` removed, original untouched, job state sane after restart.
6. No GPU in the build environment: probe falls to libx265 and the UI says "CPU mode".
7. Preview on: disk state identical before and after Scan and Test.
8. AVI, WMV, FLV and VP8 WebM fixtures become `.mkv`; a MOV fixture stays `.mov`; all pass
   5.3.3; restore brings back the original file and extension. A VP9 WebM fixture is skipped.
9. PNG and JPEG fixtures (include a JPEG with an EXIF orientation tag and a PNG with a text
   chunk): smaller, pixels identical, metadata kept, restore is byte-identical. An animated
   PNG and a `.heic` file are skipped with reasons.

## 9. Record as unverified in session-notes.md

- Quick Sync rungs 1 to 3 have not been run on real Intel hardware. First check on Unraid:
  `GET /api/compress/capabilities` reports `hevc_qsv`.
- Quality preset numbers are starting values, not tuned.
- `.heic` handling is recognize-and-skip only; no HEIC file was tested.
- Legacy-container and image results come from generated fixtures, not real library files.

Finish by adding this as Phase 9 in `SPEC.md` and the phase log.
