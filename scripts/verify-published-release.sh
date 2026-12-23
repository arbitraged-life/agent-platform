#!/usr/bin/env bash
# Exercise published bytes, not a bundle rebuilt from this checkout.
set -euo pipefail

if [[ $# != 1 || ! ${1:-} =~ ^v[0-9][A-Za-z0-9.+-]{0,63}$ ]]; then
  echo 'Usage: bash scripts/verify-published-release.sh vX.Y.Z' >&2
  exit 2
fi
tag=$1
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
if ! pin=$(jq -er --arg tag "$tag" '.[$tag] | strings | select(test("^[0-9a-f]{64}$"))' "$root/.github/published-release-pins.json"); then
  printf 'No reviewed lock digest for %s; approve its pin before verification.\n' "$tag" >&2
  exit 1
fi

stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
prefix="agent-platform-$tag"
url="https://github.com/arbitraged-life/agent-platform/releases/download/$tag/$prefix"
fetch=(curl --disable --proto '=https' --proto-redir '=https' --fail --location --silent --show-error --max-time 120)
lock="$stage/$prefix.lock.json"
bundle="$stage/$prefix.tar"
"${fetch[@]}" --max-filesize 65536 "$url.lock.json" > "$lock"
actual=$(shasum -a 256 < "$lock")
if [[ ${actual%% *} != "$pin" ]]; then
  echo 'Downloaded lock does not match the independently reviewed SHA-256.' >&2
  exit 1
fi
commit=$(git -C "$root" rev-parse --verify "refs/tags/$tag^{commit}")
if ! jq -e --arg commit "$commit" --arg name "$prefix.tar" '.commit == $commit and .artifact == $name' "$lock" >/dev/null; then
  echo 'Pinned lock does not identify this release tag and bundle name.' >&2
  exit 1
fi
"${fetch[@]}" --max-filesize 67108864 "$url.tar" > "$bundle"

# Bootstrap from reviewed source, never a script extracted from the release under test.
git -C "$root" show 5acce3fc9b75a1ce579b38cae862e5a615bfdf2c:scripts/platform-release.py > "$stage/verifier.py"
args=(--bundle "$bundle" --lock "$lock" --expected-lock-sha256 "$pin" --destination "$stage/installed")
python3 -I "$stage/verifier.py" install "${args[@]}" >/dev/null
receipt=$(python3 -I "$stage/verifier.py" verify "${args[@]}")
jq -e 'select(.status == "installed-bytes-verified") | {status, source_commit, release_sha256, verified_files}' <<< "$receipt"
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
  jq -r --arg tag "$tag" '"Verified **\($tag)**: \(.verified_files) installed files, commit `\(.source_commit)`, bundle SHA-256 `\(.release_sha256)`. No deployment."' <<< "$receipt" >> "$GITHUB_STEP_SUMMARY"
fi
