#!/usr/bin/env bash
# The combined Domain gates, restoring the committed recipe without resolving it.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
app_root=${BILIBI_TOOL_APPLICATION_ROOT:-$root}
history="$root/scripts/build_history.py"
if [[ -z ${BILIBI_HISTORY_RUN_ID:-} && ${1:-} != --history-child ]]; then
    exec python3 "$history" "$app_root" run check -- "$0" --history-child
fi
record_build_outcome() {
    local rc=$?
    if [[ -n ${BILIBI_HISTORY_RUN_ID:-} && ${BILIBI_BUILD_HISTORY:-} != off ]]; then
        python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import build_history; build_history.record_outcome(sys.argv[2], "build", "succeeded" if int(sys.argv[3]) == 0 else "failed")' "$root/scripts" "$app_root" "$rc" || true
    fi
}
trap record_build_outcome EXIT
stage() { python3 "$history" "$app_root" stage "$@"; }
# The development database is never an implicit check target.
: "${BILIBI_CHECK_DATABASE_URL:?Run ./bilibi start first or set BILIBI_CHECK_DATABASE_URL to an empty PostgreSQL 18 database (docs/guides/releasing.md)}"
python3 - <<'CHECK_DATABASE'
import os
import subprocess
from urllib.parse import urlsplit

def identity(value):
    url = urlsplit(value)
    host = url.hostname or 'localhost'
    if host in ('127.0.0.1', '::1'):
        host = 'localhost'
    # Query parameters can override libpq's path, host and port; compare the
    # connection's actual identity below as well as the normal URL shorthand.
    return host, url.port or 5432, url.path

def connected_identity(value):
    result = subprocess.run(['psql', value, '-X', '-v', 'ON_ERROR_STOP=1', '-Atqc',
                             "SELECT current_database(), extract(epoch from pg_postmaster_start_time())"],
                            capture_output=True, text=True, env={**os.environ, 'PGCONNECT_TIMEOUT': '5'})
    return result.stdout.strip() if result.returncode == 0 else None

check_url = os.environ['BILIBI_CHECK_DATABASE_URL']
dev_url = os.environ.get('DATABASE_URL')
check, dev = connected_identity(check_url), connected_identity(dev_url) if dev_url else None
if not check:
    raise SystemExit('Cannot connect to the check database. Check the port and create an empty database with createdb (docs/guides/releasing.md).')
if dev_url and (identity(check_url) == identity(dev_url) or (dev and check == dev)):
    raise SystemExit('Check database is the development database. Choose a separate empty disposable database.')
CHECK_DATABASE
export DATABASE_URL=$BILIBI_CHECK_DATABASE_URL
[[ $(psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -Atqc "SELECT current_setting('server_version_num')::int / 10000") == 18 ]] || {
    echo 'Check requires a disposable PostgreSQL 18 database.' >&2; exit 1;
}
[[ $(psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -Atqc "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' AND c.relkind IN ('r','p','v','m','f')") == 0 ]] || {
    echo 'This database already contains tables or views. Use a new empty database for each check (docs/guides/releasing.md).' >&2; exit 1;
}
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-${BILIBI_BUILD_DIR:-$app_root/build}/target}
target=x86_64-unknown-linux-gnu
stage restore python3 "$root/scripts/recipe.py" restore
cd "${BILIBI_SOURCE_DIR:-$app_root/sources}/platform"
stage install-assets npm ci --prefix apps/base/ui/assets --no-audit --no-fund
# Older saved Platform pins retain the original parity check. The checked-output
# interface was introduced by Platform #1104. A failed parity check is fatal.
unset BILIBI_DEV_CSS
if git merge-base --is-ancestor 99080113b1633c24d13b200419a13368ae04bc56 HEAD 2>/dev/null; then
    css_dir="$CARGO_TARGET_DIR/bilibi-assets"
    mkdir -p "$css_dir"
    css="$(cd "$css_dir" && pwd -P)/app.css"
    stage css-parity ./scripts/build-assets.sh --check --output "$css"
    export BILIBI_DEV_CSS="$css"
else
    stage css-parity ./scripts/build-assets.sh --check
fi
stage format cargo fmt --all -- --check
stage clippy cargo clippy --workspace --all-targets --target "$target" --locked --timings -- -D warnings
stage compile-release python3 "$root/scripts/release_build.py" "$target.$BILIBI_GLIBC"
stage verify-binaries python3 "$root/scripts/native_builder.py" --verify-binaries
stage verify-composition python3 "$root/scripts/recipe.py" verify
app="$CARGO_TARGET_DIR/$target/release/bilibi-web"
python3 "$root/scripts/recipe.py" status --binary "$app"
stage migrate "$app" migrate
# This disposable boot uses HTTP loopback, so install it explicitly as Dev.
BILIBI_ENV=development stage seed "$app" seed-production
port=${SETUP_CI_PORT:-38971}
stage boot bash -c '
    set -euo pipefail
    app=$1 port=$2
    BIND_ADDR="127.0.0.1:$port" APP_ORIGIN="http://127.0.0.1:$port" "$app" run &
    server=$!
    trap "kill \"$server\" 2>/dev/null || true; wait \"$server\" 2>/dev/null || true" EXIT
    for _ in $(seq 1 60); do
        kill -0 "$server" 2>/dev/null || { echo "App exited during boot" >&2; exit 1; }
        status=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$port/" || true)
        if [[ $status =~ ^(200|30[1-8])$ ]]; then
            echo "GET / answered $status"
            exit 0
        fi
        sleep 1
    done
    echo "GET / did not become ready" >&2
    exit 1
' _ "$app" "$port"
stage record-build python3 "$root/scripts/native_builder.py" --record-build
