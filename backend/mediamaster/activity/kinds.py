"""The registry of job kinds (Phase 10 part 2, plan §3.8). One entry per kind; nothing kind-specific
goes anywhere else. `writer` kinds change files (they take the writer lock of their folder and claim
their paths); `reader` kinds only read files or write database rows."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    name: str
    writer: bool
    pausable: bool
    stoppable: bool
    pause_words: str | None  # what Pause does, in plain words (None when not pausable)
    stop_words: str | None  # what Stop does, in plain words (None when not stoppable)
    stop_asks: bool  # Stop asks first when it throws work away (a copy or encode in progress)
    restart: str  # "paused" (writers), "stopped" (readers), "continue" (speech with its setting on)
    phases: tuple[tuple[str, int], ...]  # (phase name, share of the bar in %), summing to 100
    title: str  # the title pattern the bar shows
    # True when the kind changes files: writers do, and so does the compress queue, which is not a writer
    # (it claims its paths from its own params and has no folder lock) (A-M2). None means "as writer".
    changes_files: bool | None = None

    def __post_init__(self) -> None:
        if self.changes_files is None:
            object.__setattr__(self, "changes_files", self.writer)


_MOVE = (("moving", 98), ("removing folders", 2))

KINDS: dict[str, Kind] = {k.name: k for k in [
    Kind("sonarr_episodes", False, False, True, None,
         "Stops further requests. Episodes already sent to Sonarr stay in its queue.",
         False, "stopped", (("searching", 100),), "Requesting {n} episodes from Sonarr"),
    Kind("scan", False, True, True,
         "Pauses after the folder being read, within a few seconds. Resume reads on.",
         "Stops now. The folders not yet read keep their old totals; nothing else changes.",
         False, "stopped", (("walking", 100),), "Scanning {folder}"),
    Kind("identify", False, True, True,
         "Pauses between files. Resume continues identifying.",
         "Stops between files. Files not yet identified stay as they are.",
         False, "stopped", (("identifying", 100),), "Identifying {n} files"),
    Kind("sort", True, True, True,
         "Pauses after the file being moved, within a few seconds. Resume continues sorting.",
         "Stops after the file being moved. Files already sorted stay sorted, and each is in History.",
         True, "paused", _MOVE, "Sorting {n} files into {where}"),
    # A restart stops the automatic sort instead of pausing it: the next organize pass sorts what is still
    # planned in a new job. A paused job would keep stale claims on those files.
    Kind("sort_auto", True, True, True,
         "Pauses after the file being moved. Resume continues the automatic sort.",
         "Stops after the file being moved. Files already sorted stay sorted, and each is in History.",
         True, "stopped", _MOVE, "Sorting {n} files automatically"),
    Kind("undo", True, True, True,
         "Pauses between steps, within a few seconds. Resume continues putting files back.",
         "Stops after the step in progress. The steps done stay done and can be reverted.",
         False, "stopped", _MOVE, "Putting back {n} files"),
    Kind("revert", True, True, True,
         "Pauses between steps, within a few seconds. Resume continues reverting.",
         "Stops after the step in progress. The steps done stay done and can be reverted.",
         False, "stopped", _MOVE, "Reverting {n} steps"),
    Kind("restore", True, True, True,
         "Pauses between steps, within a few seconds. Resume continues restoring.",
         "Stops after the step in progress. The steps done stay done and can be reverted.",
         False, "stopped", _MOVE, "Restoring {n} files"),
    Kind("rename", True, True, True,
         "Pauses between files. Resume continues renaming.",
         "Stops after the file being renamed. Renames already done stay done.",
         False, "paused", _MOVE, "Renaming {n} items"),
    Kind("rename_pattern", True, True, True,
         "Pauses between files. Resume continues renaming to the naming pattern.",
         "Stops after the file being renamed. Renames already done stay done.",
         False, "paused", _MOVE, "Renaming {n} files to the naming pattern"),
    Kind("delete", True, True, True,
         "Pauses between files. Resume continues moving files to quarantine.",
         "Stops after the file being moved. Files already in quarantine stay there.",
         False, "paused", _MOVE, "Moving {n} items to quarantine"),
    Kind("duplicates_scan", False, True, True,
         "Pauses within a few seconds, between files or during a hash. Resume continues.",
         "Stops now. Duplicate groups found so far are kept.",
         False, "stopped", (("hashing", 100),), "Looking for duplicates in {folder}"),
    Kind("suspicious_scan", False, True, True,
         "Pauses within a few seconds, between files. Resume continues checking.",
         "Stops now. The suspicious files found so far are kept.",
         False, "stopped", (("checking", 100),), "Checking your library for suspicious files"),
    Kind("duplicates_remove", True, True, True,
         "Pauses between removals. Resume continues removing the approved copies.",
         "Stops after the removal in progress. Copies already removed stay in quarantine.",
         False, "paused", (("removing", 100),), "Removing {n} approved duplicates"),
    Kind("quarantine_clear", True, True, True,
         "Pauses between files. Resume continues clearing quarantine.",
         "Stops between files. Files not yet cleared stay in quarantine.",
         False, "paused", (("deleting", 100),), "Clearing {n} files from quarantine"),
    Kind("compress_scan", False, True, True,
         "Pauses between files. Resume continues the check.",
         "Stops now. Candidates found so far are kept.",
         False, "stopped", (("probing", 100),), "Checking what can be made smaller"),
    Kind("compress_test", False, True, True,
         "Pauses the sample encode within a second. Pause is not offered while a sample is checked.",
         "Stops the sample encode. The samples are removed; nothing is kept.",
         True, "stopped", (("encoding", 90), ("checking", 10)), "Testing compression of {n} videos"),
    Kind("compress_video", False, True, True,
         "Pauses the encode within a second, and it keeps its place. Resume continues the encode.",
         "Stops the encode. The unfinished file is discarded; the original is not touched.",
         True, "paused", (("encoding", 90), ("checking", 8), ("swapping", 2)), "Compressing video",
         changes_files=True),
    Kind("optimize_images", True, True, True,
         "Pauses between images. Resume continues optimizing.",
         "Stops after the image in progress. Images already optimized stay so.",
         True, "paused", (("optimizing", 100),), "Optimizing {n} images (lossless)"),
    Kind("nfo", True, True, True,
         "Pauses between files. Resume continues writing NFO files.",
         "Stops between files. NFO files already written stay, and are in History.",
         False, "paused", (("writing", 100),), "Writing NFO files for {n} files"),
    Kind("speech", False, True, True,
         "Pauses between files. Resume continues detecting spoken language.",
         "Stops. Results so far are kept.",
         False, "continue", (("detecting", 100),), "Detecting spoken language"),
    Kind("speech_model", False, False, False, None, None, False, "stopped",
         (("downloading", 100),), "Downloading the speech model"),
    Kind("imdb_refresh", False, False, True, None,
         "Stops the download or index build; the previous dataset is kept.", False, "stopped",
         (("downloading", 30), ("indexing", 70)), "Updating the IMDb dataset"),
    Kind("dataset_refresh", False, False, False, None, None, False, "stopped",
         (("downloading", 100),), "Refreshing the anime datasets"),
    Kind("backup_export", False, True, True,
         "Pauses between records. Resume continues the export.",
         "Stops. The file being written is removed; nothing is kept.",
         False, "stopped", (("records", 90), ("writing the file", 10)), "Exporting a backup"),
    Kind("backup_plan", False, True, True,
         "Pauses between records. Resume continues planning the import.",
         "Stops. The plan is discarded; nothing changes.",
         False, "stopped", (("planning", 100),), "Planning the import of a backup"),
    Kind("backup_import", True, True, True,
         "Pauses between files. Resume continues putting files back.",
         "Stops after the file being moved. Files already placed stay placed, and are in History.",
         False, "paused", (("rules", 2), ("moving", 98)), "Putting back {n} files from a backup"),
    Kind("maintenance", True, False, False, None, None, False, "stopped",
         (("pruning", 100),), "Tidying old history"),
    Kind("probe", False, False, False, None, None, False, "stopped",
         (("probing", 100),), "Checking a file"),
]}

# The words the bar shows for a state a kind is in (plan §3.8): the pause sentence of a job that
# cannot pause right now (compress during its check). Used by the compress integration.
CHECKING_PAUSE_WORDS = "Checking the new file. Pause is available after the check (about {minutes} min)."
RESTART_REASON = "The app restarted. Resume continues."
RESTART_STOP_REASON = "The app restarted. This job did not continue by itself; start it again."


def kind(name: str) -> Kind:
    try:
        return KINDS[name]
    except KeyError as exc:
        raise KeyError(f"unknown job kind {name!r}") from exc
