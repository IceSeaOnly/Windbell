#!/bin/sh
# Keep login startup messages off the native protocol. The credential stays in the
# environment of the worker and is never emitted to stdout or saved by TraceQuiet.
case "$1" in
  openai)   available="${OPENAI_API_KEY:+yes}" ;;
  typesafe) available="${TYPESAFE_API_KEY:+yes}" ;;
  *) exit 2 ;;
esac
provider="$1"
shift
if [ "$1" = "--check" ]; then
  case "$provider" in
    openai)   set -- /bin/sh -c 'test -n "$OPENAI_API_KEY"' ;;
    typesafe) set -- /bin/sh -c 'test -n "$TYPESAFE_API_KEY"' ;;
  esac
fi
if [ -n "$available" ]; then exec "$@"; fi
exec 3>&1
exec /bin/zsh -lc 'exec "$@" >&3 3>&-' tracequiet "$@" >/dev/null 2>/dev/null
