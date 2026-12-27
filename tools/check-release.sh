#!/usr/bin/env bash
# Run from a clean git archive. Test the installed package with the real bundled UI.
set -euo pipefail
rev=${1:?Pass the full Git commit ID}
[[ $rev =~ ^[a-f0-9]{40}$ ]] || exit 2
[[ ! -e verified-image && ! -e verified.json ]] || { echo "Use a fresh release directory."; exit 1; }
image="mediamaster:git-$rev"
trial="mediamaster:checks-$rev"
docker build --label "org.opencontainers.image.revision=$rev" -t "$image" .
digest=$(docker image inspect "$image" -f '{{.Id}}')
docker run --rm --network none --read-only --entrypoint python \
  -v "$PWD/backend:/work/backend:ro" -v "$PWD/tools:/work/tools:ro" \
  "$digest" /work/tools/verify_release.py --source /work > candidate.json
docker build -f tools/Dockerfile.check --build-arg "CANDIDATE=$image" -t "$trial" .
docker run --rm --network none --tmpfs /tmp:rw,exec,mode=1777 \
  -v "$PWD/backend:/work/backend:ro" -v "$PWD/tests:/work/tests:ro" \
  -v "$PWD/tools:/work/tools:ro" -v "$PWD/frontend/src:/work/frontend/src:ro" \
  -v "$PWD/pyproject.toml:/work/pyproject.toml:ro" "$trial"
test "$(docker image inspect "$image" -f '{{.Id}}')" = "$digest"
docker run --rm --network none --read-only --entrypoint python \
  -v "$PWD/tools:/work/tools:ro" -v "$PWD/candidate.json:/manifest.json:ro" \
  "$digest" /work/tools/verify_release.py --manifest /manifest.json
mv candidate.json verified.json
printf '%s\n' "$digest" > verified-image
echo "Verified $image ($digest)"
