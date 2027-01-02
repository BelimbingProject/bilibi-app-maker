#!/usr/bin/env bash
# Fill the Cargo and npm caches for an offline build of the saved composition.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
app_root=${BILIBI_TOOL_APPLICATION_ROOT:-$root}
history="$root/scripts/build_history.py"
if [[ -z ${BILIBI_HISTORY_RUN_ID:-} && ${1:-} != --history-child ]]; then
    exec python3 "$history" "$app_root" run warm -- "$0" --history-child
fi
record_build_outcome() {
    local rc=$?
    if [[ -n ${BILIBI_HISTORY_RUN_ID:-} && ${BILIBI_BUILD_HISTORY:-} != off ]]; then
        python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import build_history; build_history.record_outcome(sys.argv[2], "warm", "succeeded" if int(sys.argv[3]) == 0 else "failed")' "$root/scripts" "$app_root" "$rc" || true
    fi
}
trap record_build_outcome EXIT
stage() { python3 "$history" "$app_root" stage "$@"; }
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-${BILIBI_BUILD_DIR:-$app_root/build}/target}
platform=${BILIBI_SOURCE_DIR:-$app_root/sources}/platform
stage restore python3 "$root/scripts/recipe.py" restore
cd "$platform"
# Skip package lifecycle scripts while filling the cache; the build runs them.
stage install-assets npm ci --prefix apps/base/ui/assets --no-audit --no-fund --ignore-scripts
# No --target: an offline build may also resolve crates that only other targets use.
stage fetch-crates cargo fetch --locked
echo "Cargo and npm caches are ready for an offline build of the saved composition."
