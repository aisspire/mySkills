#!/usr/bin/env sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
launcher=${CODEX_PYTHON:-python3}
previous=
for argument do
    if [ "$previous" = "--python" ]; then
        launcher=$argument
        break
    fi
    case "$argument" in
        --python=*) launcher=${argument#--python=}; break ;;
    esac
    previous=$argument
done
exec "$launcher" -B "$script_dir/install.py" "$@"
