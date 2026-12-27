# Building and verifying a Media Master release

Use the GitHub default branch as the release source. A server has its own database,
mounts and credentials. No server needs a separate copy of the application source.
Keep those settings and all real media out of the build and test directories.

## Build

From a clean checkout on a Docker host with Bash, use a new working directory for
each commit. The archive excludes local files and uncommitted edits.

```bash
set -euo pipefail
rev=$(git rev-parse HEAD)
work=$(mktemp -d)
git archive "$rev" | tar -x -C "$work"
cd "$work"
bash tools/check-release.sh "$rev"
```

GitHub Actions runs the same command. Both environments use
`tests/release.txt`, including both UI suites. It lists test modules so newly
added cases in those modules run automatically. For a local development pass,
build the frontend and run `python -m pytest @tests/release.txt` with the
development dependencies installed. The release list is a regression suite,
not every optional test in the repository.

The script checks that all installed package files match the checkout. It
creates a separate test image with the release image as its parent and adds
the development dependencies from the lockfile. The tests run without a
network or any production volumes. The application image has no test dependencies.

## Update Unraid

Only proceed after a successful check. Keep the prior image and template.
Use the exact local image `mediamaster:git-<full commit ID>` with the image ID in
`verified-image`. Wait for active jobs and shares to finish. Stop the previous
container, back up the configuration and database, and preserve the ports,
mounts, environment and GPU settings when recreating the container. Keep the
same image tag in the Unraid template. Do not overlay individual modules
or copy frontend assets onto older releases.

Check the running container from that release's working directory.

```bash
test "$(docker inspect -f '{{.Image}}' mediamaster)" = "$(cat verified-image)"
test "$(docker inspect -f '{{.State.Health.Status}}' mediamaster)" = healthy
docker exec -i mediamaster python -c "$(cat tools/verify_release.py)" --manifest - < verified.json
```

Keep the release directory and manifest with the deployment record.
If verification fails, stop the replacement and restore the previous image
and template. For database migrations, check schema compatibility before
restarting an older build.

The default library policy preserves existing library boundaries and holds
external subtitle variants for review. Setting `MEDIAMASTER_PRESERVE_LIBRARIES=false`
allows routing by match. Setting `MEDIAMASTER_REVIEW_EXTERNAL_SUBTITLES=false`
enables the subtitle transfer workflow. Keep the default safeguards for libraries
where a different audio track or separate subtitle might be intentional.
