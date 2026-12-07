#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
compose=(docker compose --env-file .env.public -f compose.public.yml)
exec 9>/run/lock/servicepilot-guided-maintenance.lock
if ! flock -n 9; then
    echo "Guided maintenance is already running."
    exit 0
fi

check() {
    local status=0
    "$@" python -m servicepilot.guided.cleanup --check || status=$?
    case "$status" in
        0) return 0 ;;
        3|4) exit 0 ;;
        *) echo "Guided maintenance check failed (exit $status)." >&2; exit "$status" ;;
    esac
}

check "${compose[@]}" exec -T api

restore_services() {
    local status=$?
    trap - EXIT
    if ! "${compose[@]}" up -d --no-build --no-deps --no-recreate --wait --wait-timeout 180 worker api; then
        echo "Could not restore the API and worker. Check Compose service logs." >&2
        exit 1
    fi
    exit "$status"
}
trap restore_services EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Stop accepting new work before stopping the worker. Recheck for visits created
# between the preflight and the stop, then avoid deleting during an active visit.
"${compose[@]}" stop api worker
check "${compose[@]}" run --rm -T --no-deps worker
"${compose[@]}" run --rm -T --no-deps worker python -m servicepilot.guided.cleanup \
    --services-stopped --batch 100 --drain
