#!/usr/bin/env bash
set -eu
root=$(cd -- "$(dirname -- "$0")/../.." && pwd -P)
export EXPROBOT_HOME="${CMD_EXPROBOT_HOME:-$root/data/tmp/exprobot_home}"
export PYTHONPATH="$root/vendor/exprobot"
export PYTHONDONTWRITEBYTECODE=1
python="$root/.venv/bin/python"
if [ "${1:-}" = register-script ]; then
    shift
    exp=$1; path=$2; result=$3; limit=$4
    shift 4
    exec "$python" -B -m exprobot register "$exp" --cwd "$root" --result "$result" --timeout "$limit" -- "$python" -B "$path" "$@"
fi
if [ "${1:-}" = compare ] && [ "${3:-}" = '' ]; then
    exec "$python" -B -m exprobot compare "$2"
fi
if [ "${1:-}" = compare ]; then
    exec "$python" -B -m exprobot compare "$2" --against "$3"
fi
exec "$python" -B -m exprobot "$@"
