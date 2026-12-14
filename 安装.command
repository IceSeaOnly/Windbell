#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
src="$PWD"
data="${TRACEQUIET_DATA:-$HOME/Library/Application Support/TraceQuiet}"
dst="$data/app"
manifests="${TRACEQUIET_MANIFESTS:-$HOME/Library/Application Support/Google/Chrome/NativeMessagingHosts}"
mkdir -p "$dst"
if [[ "$src" != "$dst" ]]; then
  # A source checkout has no bundled executable. Build before updating a working installation.
  if [[ ! -x "$src/风铃.app/Contents/MacOS/风铃" || -d "$src/.git" ]]; then
    build_dir="$(mktemp -d)"
    trap 'rm -rf "$build_dir"' EXIT
    for part in desktop extension; do
      /usr/bin/ditto "$src/$part" "$build_dir/$part"
    done
    "$build_dir/desktop/build.sh"
    /usr/bin/ditto "$build_dir/风铃.app" "$dst/风铃.app"
  else
    /usr/bin/ditto "$src/风铃.app" "$dst/风铃.app"
  fi
  for part in extension host desktop requirements.txt; do
    /usr/bin/ditto "$src/$part" "$dst/$part"
  done
fi
if ! "$dst/风铃.app/Contents/MacOS/风铃" --version >/dev/null 2>&1; then "$dst/desktop/build.sh"; fi
py=""
for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)" /usr/bin/python3; do
  if [[ -x "$candidate" ]] && "$candidate" -c 'import sys;sys.exit(sys.version_info < (3,10))'; then py="$candidate";break;fi
done
if [[ -z "$py" ]]; then echo '请先安装 Python 3.10 或更高版本后再运行安装。';exit 1;fi
if [[ ! -x "$data/runtime/bin/python" ]]; then "$py" -m venv "$data/runtime";fi
"$data/runtime/bin/python" -m pip --disable-pip-version-check install -r "$dst/requirements.txt"
(cd "$dst/host" && TRACEQUIET_DATA="$data" "$data/runtime/bin/python" -B -c 'from store import open_db; open_db().close()')
"$data/runtime/bin/python" -B "$dst/host/register.py" "$dst" "$manifests"
# Keep the previous signed desktop bundle recoverable during the name change.
old_app="$dst/TraceQuiet.app"
if [[ -d "$old_app" && ! -L "$old_app" ]] && [[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$old_app/Contents/Info.plist" 2>/dev/null || true)" == local.tracequiet.desktop ]]; then
  backup="$(mktemp -d "$data/desktop-backup.XXXXXX")"
  mv "$old_app" "$backup/TraceQuiet.previous"
fi
echo "风铃安装完成。已安装的扩展可在 chrome://extensions 重新加载。首次安装请开启开发者模式，点击“加载已解压的扩展程序”，选择下方目录。"
echo "$dst/extension"
if [[ "${TRACEQUIET_NO_OPEN:-0}" != 1 ]]; then
  open "$dst/风铃.app"
  open -R "$dst/extension"
fi
