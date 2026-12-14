#!/bin/sh
# Keep login startup messages off the native protocol. The credential stays in the
# environment of the worker and is never emitted to stdout or saved by TraceQuiet.
if [ -n "${OPENAI_API_KEY:-}" ]; then exec "$@"; fi
exec 3>&1
exec /bin/zsh -lc 'exec "$@" >&3 3>&-' tracequiet "$@" >/dev/null 2>/dev/null
