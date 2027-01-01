# mediamaster

Self-hosted media organizer. `SPEC.md` is the source of truth; `session-notes.md` tracks build state.

- Backend: `backend/mediamaster` (FastAPI, SQLite WAL, Alembic). Run: `uv sync && MEDIAMASTER_CONFIG_DIR=./devconfig .venv/bin/mediamaster`.
- Frontend: `frontend/` (React + Vite + TypeScript). Dev: `cd frontend && npm ci && npm run dev`.
- Tests: `uv run pytest`. Phase 0 check: `tools/check_phase0.sh`.
- Container: `Dockerfile`, `docker-compose.yml` (development, fixtures only), `unraid/mediamaster.xml`.

## Libraries and bulk actions

**Settings → Folders → Mixed** adds an optional library alongside Movies, TV and Anime. Scan media already in Mixed to match and organize it there using the appropriate naming pattern. The separate **New files** inbox still routes incoming titles to their dedicated libraries.

**Settings → Advanced → Require typed confirmation** is on by default. In Files, type SORT, RENAME, DELETE or FILTER for operations affecting 50 or more files. Search and column ordering use the current list size. Escape or Cancel leaves the action unapplied. Turning off this prompt keeps ordinary deletion warnings, locks and stale-selection checks. Older API clients can still request a plan and use its token. This UI preference does not enable unattended moves or change background jobs.

## Sonarr and Radarr

In **Settings → Sonarr and Radarr**, enter each server's base URL and API key, then choose **Test and save**. With Docker, use a hostname or IP that the Media Master container can reach. Include any reverse proxy path and leave off `/api/v3`. The connection is encrypted with the same local key as other source credentials. **Disconnect** removes the saved connection.

Configure your root folders, indexers and download client in each manager. Either connection works on its own. Discover uses the managers' API v3 and requires no separate request server.

### Find a new title

1. Open **Discover**, search by title and check the year and poster. Choose **Movies** or **TV series** to narrow the results. Posters load from TMDB or TheTVDB.
2. Choose a quality profile and, if there are several destinations, a folder. Media Master loads the current profiles directly from the selected manager. It suggests the only profile or a unique 1080p profile when available.
3. With the default language settings, **Add & search** asks Radarr to monitor and search for the movie, or Sonarr to monitor and search for the first season. Choose **All seasons** to include future episodes.
4. To filter by **Audio language** or **Subtitles**, choose a language before adding. **Add & continue** adds the title unmonitored. Choose a missing episode for TV, then **Find releases**, review the match and select **Request download**. If Sonarr is still syncing, use **Refresh details**. Subtitle matching uses release labels and custom formats, which can be incomplete or inaccurate.

**Save movie preset** and **Save TV preset** remember the quality and language choices in this browser. The TV preset also applies to tracked shows in Discover and to episode batches in Files. Folder and episode selections are never saved as part of a preset. Reconnecting the manager or changing its profiles or languages invalidates the saved preset. Use **Forget** to clear a saved preset.

Titles already in a manager open directly to the missing files. Import known local copies into that manager first. Media Master rechecks the selection, connected server, profiles and library state before submitting. **History** records accepted requests. Check the manager's queue for actual download progress.

### Request several episodes or a season

1. Open a tracked series in **Discover**, or right-click a TV or anime folder in **Files** and choose **Find missing episodes**. For a new series, choose **Choose episodes or seasons** when adding it to Sonarr.
2. Click **Select episodes**. Check individual episodes across seasons or check a season heading for all its missing aired episodes. Specials have their own heading.
3. Choose **Review selection**. Check the list and set one quality profile, audio language and subtitle preference. Click **Download** once to start the batch.

Media Master searches one episode at a time in **Activity**. It requests the highest-ranked Sonarr-approved individual release that matches the preset, using quality order and then custom format score. It skips episodes with no match and never switches to a season pack or relaxes your preferences. Subtitle matches rely on release labels. The series profile stays unchanged.

You can close the dialog and reopen **Activity → Jobs → More details** to see each episode's result. Stop cancels remaining requests. Already accepted requests stay in Sonarr. If a response was lost, check the Sonarr queue before trying again. A restart stops unfinished batches without resending them.

### Fill gaps or upgrade files

Match the video in Media Master and keep the show in Sonarr or at least one movie from the collection in Radarr.

- In **Files**, right-click a TV or anime folder in the sidebar or file list and choose **Find missing episodes**. If the folder contains several matched titles, filter the list and choose a series. The missing list covers the whole series. It excludes local files, queued episodes and episodes that haven't aired. Select an episode to review releases before requesting a download.
- You can also right-click a matched file or series group, or select a greyed-out entry in the details pane. For a movie collection, choose **Find missing movies**. To add a movie outside Radarr, select its preset and root folder and choose **Add to Radarr**. This adds it unmonitored, with automatic search off.
- Choose a quality preset, audio language and optional subtitle language. **No preference** includes releases without a subtitle label.
- Right-click an existing file and choose **Find better versions** to compare it against releases ranked higher by the preset's quality order or custom format score. The manager needs to have imported the current file. With upgrades disabled, you can still compare results. Enable upgrades in the manager's quality profile to request one.
- Select a release and confirm **Request download** or **Request upgrade**. Only manager-approved, single-title results can be requested. The preset filters this search and leaves the assigned profile of an existing series or movie unchanged. Results expire after five minutes. Check the manager's queue for download and import progress. An upgrade may replace the original file.

## Sorting out of Other

Add **Other** under Settings → Folders as a source for files that belong in Movies, TV or Anime. When automatic sorting is enabled, verified matches are renamed using your naming patterns and moved with their companion files. A series stays with its existing episodes. Review holds, duplicates and locked files stay in place. Moving a completed download changes its path and may interrupt seeding. The separate **Mixed** option keeps titles together.

Other checks for new files every ten minutes when scheduled scans are enabled. A server with global timers off can enable just this source with the persisted `other_auto_scan` setting. Turning off organizing for the folder stops automatic moves.

## Shared Links

In **Files**, right-click a video and choose **Share**. You can close the dialog immediately. Open **Shared Links** to track preparation, search by title or path, sort by views or expiry, copy, retry or remove links. Views include watch-page opens and initial video requests, so they are estimates rather than unique viewers. **Remove matching** applies to the current filter across every page. **Remove all** asks for confirmation and revokes only the links shown when you opened the confirmation. Neither action removes library files.

For a show, right-click its folder and choose **Share series**. Choose the title, quality and expiry, then **Create and copy series link**. This takes a snapshot of video files inside the folder and its season subfolders, excluding hidden files and symlinks. A library root cannot be shared as a series. New episodes require a fresh link. A moved or replaced direct-play file will need a fresh link too. Each episode is prepared in order with original video passthrough when compatible. The page uses one player, a season selector and optional autoplay. The first episode can play while the others prepare. Removing the link or letting it expire revokes the playlist, thumbnails and episode requests together.

Watch pages start on **Auto**. The player uses the screen width, data saver setting and connection estimate when available. Use **Quality** to switch without losing your position. The badge on the thumbnail shows the shared video's short edge in pixels. A full-length smaller Discord encode is reused where available. Additional renditions and tracks are prepared on first use and take extra cache space. Browser autoplay rules may require starting muted or pressing Play.

**Audio** prefers the main English mix unless the person sharing chose a different default. With non-English or unidentified audio, the player enables English subtitles when available. **Subtitles → Off** disables selectable subtitles. The link includes alternate audio and supported text or Blu-ray PGS tracks, including matching local text companions such as `Movie.eng.srt`. Embedded bitmap captions are unavailable on trimmed clips. Burned-in captions remain part of the picture. Use **Fullscreen with captions** for PGS where supported. These controls apply to the web player. Direct MP4 embeds play the prepared soundtrack.

Under **Settings → Share links → Share accent colors**, choose a color and select **Save colors**. Reset one color with **Reset**, or use **Reset to defaults** and save. Movies use green, TV uses blue, Anime uses red, and unclassified media uses purple. A movie or TV match takes precedence over its folder, except for anime. Recoloring keeps the chosen background and video intact.

## Video links for Discord

Point a public HTTPS reverse proxy at the share service on port 8643. Keep the administration port 8642 private. Set the public address in the share settings. In Files, open **Share** on a video and wait for **Ready**. Choose **Copy** and paste just the MP4 URL. Matched videos include the available movie or episode details and rating in the Discord card. **Copy watch link** shares the browser player. Both link formats use the same 16:9 Discord artwork. Black borders are trimmed before fitting the background, leaving the poster, text and actual playback proportions intact. **Open** uses the original browser player. A trimmed share includes only the selected clip.

For new videos, MediaMaster samples the shared video and favors sharp, well-lit detail in the open space to the right of the poster and play button. Choose **Background** on a ready video in the share dialog or **Shared links**. Select a suggested frame, drag the timeline, or step by one second. The star marks the recommendation and the check marks your selection. The preview shows the finished artwork with a play button for reference. **Save background** updates both links without encoding the movie again. Use **Auto pick** to restore automatic selection. Copy a fresh link for a new Discord post after saving. Existing posts may keep cached artwork.

MediaMaster keeps the original share and prepares a full-duration H.264/AAC copy for Discord when the share exceeds 490 MiB. This is a conservative target for Discord's media proxy. The copy may use a lower resolution or bitrate. A lightweight poster track lets the link crawler inspect large files quickly. The 16:9 thumbnail places the poster, title, movie or TV label, year, genres and rating over a lightly softened video frame. The watch page keeps the full synopsis. Player requests use the full timeline with byte ranges. If encoding fails, the browser link remains available. Apple Messages still has its separate short clip.

If a previous card shows eight seconds, choose **Refresh link**, copy the updated URL and paste it into a new message. The token and expiry stay the same. Forward the User-Agent and Range headers and respect Cache-Control on the public listener. Check /config/logs/mediamaster.log for Discordbot requests. The request log records route patterns without the share token.

Anyone with the link can play and save the video. Expiry and revocation stop new requests to the server. Discord controls inline playback and may limit large videos.

## Spoken language (optional)

Settings › Spoken language listens to audio tracks that carry no language tag and notes the language it hears, shown as "detected" (a real tag always wins; files are never changed). It is off by default and its packages are not in the default install or image:

- From source: `uv sync --extra speech`.
- Docker: build with `--build-arg MEDIAMASTER_EXTRAS=speech` (about 90 MB more).

Turning it on downloads the Whisper tiny model once (116 MB download, 103 MB kept in `/config/models`) from GitHub releases. The engine is Whisper tiny as ONNX (onnxruntime); see session-notes.md for why it is not faster-whisper.

## History and seven-day rollback

Open **History** for a permanent, searchable log of managed file changes. Select a change to see its steps and local rollback deadline. **Can be reverted** filters the list. Revert the whole change or a single eligible file. Conflicts are skipped and reported.

- The seven days start when a change finishes. The number of later changes has no effect. History keeps its records after rollback expires. An upgrade cannot recover records already pruned by older builds.
- Sorts, renames, removals, duplicate cleanup, compression, move-based restores, undo, backup imports, item locks, naming templates and ordinary library settings use the journal. The log records operations and old values. It does not snapshot the library. Protect the database in `/config` along with the media.
- **Quarantine** is on by default. Files removed from Files, Duplicates or Suspicious go to quarantine for seven days. Choose **Undo changes**, search by filename or path, and select **Revert** or **Restore**. Nightly cleanup removes eligible files after the retention period, never before the seven-day rollback window ends.
- The **Quarantine** switch in History and Settings saves immediately. Turning it off requires confirmation. Each new permanent deletion also requires confirmation and is recorded without an undo option. Turning it off never empties quarantine or changes protection for compression originals.
- You can extend retention in **Settings → Quarantine**. Use **Files → Quarantine** to recover a retained file after its History deadline. Files without a verifiable removal record cannot be permanently cleared from this screen.
- Sonarr and Radarr connection changes and accepted requests are audit entries. Files those services later replace are outside Media Master's rollback. Cleanup, reversals, restores from quarantine and legacy changes without sufficient evidence are also read-only. Login details, API keys and internal caches are outside the change log.
- Routine actions check the plan in the background. Bulk confirmation and conflict resolution remain available. A stale or unsafe operation is refused.

## Compression in Files

Open **Files** to compress videos or optimize pictures. **Compress video** re-encodes only the picture to HEVC or AV1. The conversion is lossy. The app copies audio, subtitles, attachments and chapters, then checks each file before replacement. It verifies track layout, chapter count, timing, frame count and picture quality. Copied audio and subtitle checksums are checked by default. **Optimize images (lossless)** rewrites PNG and JPEG files smaller with identical pixels. Originals move to quarantine (`<data>/.mediamaster-trash`) with a seven-day History rollback window. The retention setting `compress_keep_originals_days` defaults to 7.

- Needs `ffmpeg` and `ffprobe` on PATH. The Docker image ships jellyfin-ffmpeg: pass the Intel GPU in with `--device /dev/dri:/dev/dri` (Unraid: the "Intel GPU" field) for Quick Sync; without it Compress runs in "CPU mode" (libx265, slow). `docker build --build-arg FFMPEG=static .` keeps the smaller static ffmpeg without Quick Sync.
- Both Compose files default to `MEDIAMASTER_COMPRESS_SPEED=fast`. This uses x265 superfast with a one-step CRF reduction, Quick Sync veryfast, NVENC p2 or SVT-AV1 preset 10. The encoder probe, sample and full encode use the same speed. Hardware support depends on the host, driver and devices passed into Docker.
- Set `MEDIAMASTER_COMPRESS_SPEED=efficient` and recreate the container to use the earlier, slower encoder presets. Faster settings can produce larger files or fewer accepted results on some material. Try a sample first. Both modes keep the same quality and minimum savings checks.
- The media share (`/data`) must be mounted read-write.
- Image optimizing uses `pyoxipng`, `mozjpeg-lossless-optimization` and `Pillow` (default install; loaded only while images are optimized).
- HDR and Dolby Vision video, interlaced video, hard-linked files and files changed in the last 15 minutes are left alone.

## Metadata and performance checks

In **Settings**, TV and anime previews share the same TVmaze rate limit and cache. The movie preview uses the installed IMDb data. Run the IMDb update from Settings before using movie lookup on a new installation. Source order and enabled providers control automatic matching. Uncertain matches still go to review.

For a local comparison on generated data, run these commands from the repository root in PowerShell. The tools use temporary libraries and require no mounted media or provider credentials.

```powershell
docker build -t mediamaster:optimized .
docker run --rm --network none --no-healthcheck --user 1000:1000 --entrypoint python -v "${PWD}/tools:/tools:ro" mediamaster:optimized /tools/benchmark_library.py
docker run --rm --network none --no-healthcheck --user 1000:1000 --entrypoint python -v "${PWD}/tools:/tools:ro" mediamaster:optimized /tools/benchmark_compression.py
```

The library benchmark uses 10,000 synthetic rows and plans 1,000 episodes. The video benchmark times three jobs on the same eight-second 720p test pattern, including verification and replacement. The results depend on the storage, CPU, available encoders and footage.

## NFO files (optional)

Settings › NFO files writes a Kodi / Jellyfin / Plex `.nfo` beside each sorted file and a `tvshow.nfo` in each show folder. Use the write button for previously sorted files. Existing NFO files are preserved. Undo removes generated NFOs unless you edited them.
