#!/bin/sh
set -eu
CDPATH='' cd -P -- "$(dirname -- "$0")"
if [ ! -x .venv/bin/python ]; then
    printf '%s\n' '缺少 .venv/bin/python，请先按 docs/PI.md 在树莓派创建项目环境。' >&2
    exit 1
fi

for arg in "$@"; do
    case "$arg" in
        --eval|--logs|--logs=*|--telemetry|--telemetry=*|--log-file|--log-file=*|--telemetry-file|--telemetry-file=*|--robot|--robot=*|--metrics|--metrics=*|--sim2real|--sim2real=*)
            exec .venv/bin/python -X utf8 -m robopilot "$@"
            ;;
    esac
done
exec .venv/bin/python -X utf8 -m robopilot --logs host --telemetry host "$@"
