#!/usr/bin/env bash
set -euo pipefail

export RAY_AUTH_MODE="${RAY_AUTH_MODE:-token}"
export RESULTS_DIR="${RESULTS_DIR:-/resultdbs}"
export RESULTS_MAX_SIZE="${RESULTS_MAX_SIZE:-20G}"

database_dir=$(realpath -m -- "${DATABASE_DIR:-/database}")
RESULTS_DIR=$(realpath -m -- "$RESULTS_DIR")
if [[ "$database_dir" == / || "$RESULTS_DIR" == / || "$RESULTS_DIR" == "$database_dir" || "$RESULTS_DIR" == "$database_dir/"* ]]; then
    printf 'DATABASE_DIR must not be /, and RESULTS_DIR must be outside DATABASE_DIR.\n' >&2
    exit 1
fi
mkdir -p -- "$database_dir" "$RESULTS_DIR"

declare -A services=()
token_dir=
stop_services() {
    (( $# )) || return 0
    local pid deadline=$((SECONDS + 4))
    local -a running=("$@")
    kill -TERM "$@" 2>/dev/null || true
    while (( ${#running[@]} && SECONDS < deadline )); do
        sleep 0.2
        running=()
        for pid in "$@"; do
            if kill -0 "$pid" 2>/dev/null; then
                running+=("$pid")
            fi
        done
    done
    if (( ${#running[@]} )); then
        kill -KILL "${running[@]}" 2>/dev/null || true
    fi
    wait "$@" 2>/dev/null || true
}

cleanup() {
    # Let the web process disconnect from Ray before stopping the head.
    if [[ -n "${services[Web]:-}" ]]; then
        stop_services "${services[Web]}"
        unset 'services[Web]'
    fi
    stop_services "${services[@]}"
    if [[ -n "$token_dir" ]]; then
        rm -f -- "$token_dir/auth_token"
        rmdir -- "$token_dir"
    fi
}
trap cleanup EXIT
trap 'exit 0' TERM INT

archive_fingerprint() {
    local archive_info
    # rclone cat can succeed without writing any bytes if the object is absent.
    if ! archive_info=$(rclone lsjson --stat --hash-type MD5 "$archive"); then
        printf 'Cannot check the database archive in Allas: %s\n' "$archive" >&2
        return 1
    fi
    if ! python -c '
import json, sys
info = json.load(sys.stdin)
if info["IsDir"] or info["Size"] <= 0:
    sys.exit(1)
print(json.dumps([info["Size"], info["ModTime"], info.get("Hashes", {})], sort_keys=True))
' <<< "$archive_info"; then
        printf 'Database archive missing or empty in Allas: %s\n' "$archive" >&2
        return 1
    fi
}

fetch_database() (
    local child_pid= complete= status fingerprint downloaded_fingerprint
    trap 'exit 1' TERM INT

    fingerprint=$(archive_fingerprint)
    if [[ ! -e "$database_dir/.database-download-in-progress" &&
        -f "$DATABASE/database.duckdb" && -f "$DATABASE/ase.sqlite.db" &&
        -f "$fingerprint_file" && $(cat -- "$fingerprint_file") == "$fingerprint" ]]; then
        printf 'Local database matches the archive in Allas.\n'
        exit 0
    fi

    touch -- "$database_dir/.database-download-in-progress"
    # Clear partial downloads and the previous database layout to make room.
    rm -rf -- "$DATABASE" "$database_dir"/.download.*
    rm -f -- "$database_dir"/{database.duckdb,database.ase.sqlite.db}{,.zst}
    trap '
        if [[ -n "$child_pid" ]]; then
            stop_services "$child_pid"
        fi
        if [[ -z "$complete" ]]; then
            rm -rf -- "$DATABASE"
        fi
    ' EXIT

    printf 'Downloading database archive: %s\n' "$archive"
    rclone cat "$archive" | tar --zstd -xf - -C "$database_dir" &
    child_pid=$!
    status=0
    wait "$child_pid" || status=$?
    child_pid=
    if (( status != 0 )); then
        printf 'Database archive download or extraction failed (status %d): %s\n' "$status" "$archive" >&2
        exit "$status"
    fi
    if [[ ! -f "$DATABASE/database.duckdb" || ! -f "$DATABASE/ase.sqlite.db" ]]; then
        printf 'Incomplete database directory: %s\n' "$DATABASE" >&2
        exit 1
    fi
    # Do not mark a download current if the source changed during extraction.
    downloaded_fingerprint=$(archive_fingerprint)
    if [[ "$downloaded_fingerprint" != "$fingerprint" ]]; then
        printf 'Database archive changed during download: %s\n' "$archive" >&2
        exit 1
    fi
    printf '%s\n' "$fingerprint" > "$fingerprint_file"
    rm -f -- "$database_dir/.database-download-in-progress"
    complete=1
)

export RCLONE_S3_ENDPOINT=https://a3s.fi RCLONE_S3_PROVIDER=Ceph
export DATABASE="$database_dir/database.apitofsim"
archive=":s3,env_auth:apitofsim-data/${DATABASE##*/}.tar.zst"
fingerprint_file="$database_dir/.database-archive-fingerprint"
fetch_database &
services[Database]=$!
wait "${services[Database]}"
unset 'services[Database]'

# Use the local head by default. Explicit external addresses still work.
if [[ "${RAY_ADDRESS:-local}" == local || "${RAY_ADDRESS:-}" == auto ]]; then
    if [[ "${RAY_AUTH_MODE,,}" == token && -z "${RAY_AUTH_TOKEN:-}" && -z "${RAY_AUTH_TOKEN_PATH:-}" ]]; then
        # Rahti can assign a UID with no writable home.
        token_dir=$(mktemp -d)
        export RAY_AUTH_TOKEN_PATH="$token_dir/auth_token"
        (umask 077; python -c 'import secrets; print(secrets.token_hex(32))' > "$RAY_AUTH_TOKEN_PATH")
    fi
    ray start --head --port=6379 --block --disable-usage-stats &
    services[Ray]=$!
    export RAY_ADDRESS=auto
    deadline=$((SECONDS + 120))
    # The Ray CLI can take more than five seconds on a CPU-limited pod.
    printf 'Waiting for Ray to become ready.\n'
    while true; do
        # A successful CLI exit only proves GCS is reachable; autoscaler
        # status may not yet be available.
        if probe_output=$(timeout --verbose 20s ray status 2>&1) &&
            [[ -n "$probe_output" && "$probe_output" != *"No cluster status."* ]]; then
            printf '%s\n' "$probe_output"
            break
        fi
        if ! kill -0 "${services[Ray]}" 2>/dev/null; then
            status=0
            wait "${services[Ray]}" || status=$?
            printf '%s\n' "$probe_output" >&2
            printf 'Ray exited before becoming ready (status %d).\n' "$status" >&2
            unset 'services[Ray]'
            exit "$(( status == 0 ? 1 : status ))"
        fi
        if (( SECONDS >= deadline )); then
            printf '%s\n' "$probe_output" >&2
            printf 'Ray did not become ready within 120 seconds.\n' >&2
            exit 1
        fi
        sleep 1
    done
fi

dirroof --size "$RESULTS_MAX_SIZE" --recursive --evict-depth 1 "$RESULTS_DIR" &
services[Roof]=$!
# The web process owns the in-memory job queue, so run one worker.
uvicorn vms:app --host 0.0.0.0 --port 8080 --workers 1 &
services[Web]=$!

# Include children that exited before the other services finished starting.
while true; do
    for service in "${!services[@]}"; do
        pid=${services[$service]}
        if ! kill -0 "$pid" 2>/dev/null; then
            status=0
            wait "$pid" || status=$?
            printf '%s exited unexpectedly (status %d).\n' "$service" "$status" >&2
            unset 'services[$service]'
            exit "$(( status == 0 ? 1 : status ))"
        fi
    done
    sleep 1
done
