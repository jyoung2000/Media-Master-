Build mediaMaster, a self-hosted media organizer, on this computer. Advance the build by exactly one phase per run.

Project folder: D:\mediaMaster on this computer (in the device shell: $HOME/mnt/mediaMaster). It holds SPEC.md (the source of truth), CLAUDE_CODE_PROMPT.md (the prompt for each phase) and session-notes.md (state and build environment).

Steps:

1. Read session-notes.md first. Its "Build environment" section overrides other instructions where they differ.
2. Look at its Phase log.
   - A phase is "in progress" and started less than 3 hours ago: another run is active. Stop now and change nothing.
   - A phase is "failed", or phases 0 to 6 are all "done": the build is blocked or finished. Turn off the scheduled task named "mediaMaster build: next phase", say so in one line, and stop.
   - Otherwise take the first phase that is "not started", or "in progress" for more than 3 hours.
3. Set that phase to "in progress" with the current time and save session-notes.md to the project folder before doing anything else.
4. Open CLAUDE_CODE_PROMPT.md and carry out the prompt for that phase: the Phase 0 prompt for phase 0; for phases 1 to 6 the Phase prompt with N filled in, plus the extra instructions it lists for phases 2, 4 and 5.
5. Run the phase check. If it fails, fix and re-run, up to two more attempts. Record the result in the Phase log: "done" with the check's result line, or "failed" with the reason. List anything unverified.
6. Limits:
   - Work only inside D:\mediaMaster and this session's own scratch space.
   - Never read or touch real media. Use only generated fixtures.
   - Do not change any approval, permission or safety setting.
   - If a step needs an approval that nobody answers, follow the fallback in session-notes.md. If there is none, record it under Open questions, mark the phase "failed: waiting for approval", and stop.
7. Mirror the work back to the project folder, then finish with a short summary: phase, check result, what is unverified, what the next run will do.
