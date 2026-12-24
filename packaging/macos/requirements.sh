#!/bin/sh
# Write to FILE the packages of an environment, with the versions and hashes in
# uv.lock, for pip install -r.
#
#   packaging/macos/requirements.sh app|dmg FILE
#
# app: what the app needs, and the tools that build it
# dmg: the tool that makes the disk image
set -eu
command -v uv >/dev/null || { echo "uv not found; run: brew install uv" >&2; exit 1; }
case $1 in
  app) set -- "$2" --no-default-groups --group build --no-emit-project ;;
  dmg) set -- "$2" --only-group dmg ;;
  *) echo "unknown environment $1; use app or dmg" >&2; exit 1 ;;
esac
file=$1
shift
uv export -q --locked --project "$(dirname "$0")/../.." "$@" -o "$file"
