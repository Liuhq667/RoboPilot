#!/bin/sh
set -eu
CDPATH='' cd -P -- "$(dirname -- "$0")"
if [ ! -x .venv/bin/python ]; then
    printf '%s\n' '缺少项目虚拟环境，请先按 README.md 中的 Ubuntu 部署步骤安装依赖。' >&2
    exit 1
fi
unset PYTHONHOME PYTHONPATH
if [ "$#" -eq 0 ]; then
    set -- --live --provider menu
elif [ "$#" -eq 2 ] && [ "$1" = "--project" ]; then
    set -- --live --provider menu "$@"
fi
exec .venv/bin/python -B -X utf8 -m robopilot "$@"
