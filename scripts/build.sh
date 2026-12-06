#!/usr/bin/env bash
# Compile the saved composition without resolving a new dependency set.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
app_root=${BILIBI_TOOL_APPLICATION_ROOT:-$root}
history="$root/scripts/build_history.py"
if [[ -z ${BILIBI_HISTORY_RUN_ID:-} && ${1:-} != --history-child ]]; then
    exec python3 "$history" "$app_root" run build -- "$0" --history-child
fi
record_build_outcome() {
    local rc=$?
    if [[ -n ${BILIBI_HISTORY_RUN_ID:-} && ${BILIBI_BUILD_HISTORY:-} != off ]]; then
        python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import build_history; build_history.record_outcome(sys.argv[2], "build", "succeeded" if int(sys.argv[3]) == 0 else "failed")' "$root/scripts" "$app_root" "$rc" || true
    fi
}
trap record_build_outcome EXIT
stage() { python3 "$history" "$app_root" stage "$@"; }
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-${BILIBI_BUILD_DIR:-$app_root/build}/target}
platform=${BILIBI_SOURCE_DIR:-$app_root/sources}/platform
target=x86_64-unknown-linux-gnu
stage restore python3 "$root/scripts/recipe.py" restore
cd "$platform"
stage install-assets npm ci --prefix apps/base/ui/assets --no-audit --no-fund
stage css-parity ./scripts/build-assets.sh --check
stage compile-release cargo zigbuild --workspace --release --target "$target.$BILIBI_GLIBC" --locked --timings
stage verify-binaries python3 "$root/scripts/native_builder.py" --verify-binaries
stage verify-composition python3 "$root/scripts/recipe.py" verify
stage record-build python3 "$root/scripts/native_builder.py" --record-build
python3 "$root/scripts/recipe.py" status --binary "$CARGO_TARGET_DIR/$target/release/bilibi-web"
echo "Built saved release programs in $CARGO_TARGET_DIR/$target/release. Run ./bilibi release to release them (add --tag setup-vX.Y.Z to choose the version yourself)."
