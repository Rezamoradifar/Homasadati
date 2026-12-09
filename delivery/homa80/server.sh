#!/usr/bin/env bash
# Fetch a pinned release. With "status", only the public blockchain reader runs.
set -euo pipefail
umask 077

usage() {
  echo "Usage: bash server.sh status|register <40-character Git commit> <funding tx> <root address> [local encrypted archive]" >&2
  exit 2
}

[[ $# -ge 4 && $# -le 5 ]] || usage
mode=$1
rev=$2
funding=$3
root_address=$4
[[ $mode == status || $mode == register ]] || usage
[[ $rev =~ ^[a-fA-F0-9]{40}$ && $funding =~ ^0x[a-fA-F0-9]{64}$ && $root_address =~ ^0x[a-fA-F0-9]{40}$ ]] || usage
base_url="https://raw.githubusercontent.com/Rezamoradifar/Homasadati/$rev/delivery/homa80"

if [[ $mode == status ]]; then
  checker=$(mktemp)
  trap 'rm -f -- "$checker"' EXIT
  curl -fsSL --retry 2 "$base_url/status.py" -o "$checker"
  python3 "$checker" --funding "$funding" --root "$root_address"
  exit
fi

if command -v tmux >/dev/null && tmux has-session -t '=homa80' 2>/dev/null; then
  exec tmux attach-session -t '=homa80'
fi
archive=${5:-$HOME/homa80/BNB-100-Ordered-Private-Keys.zip}
[[ -f $archive && -r $archive ]] || { echo "Upload the encrypted key archive by SFTP to $archive first." >&2; exit 1; }
archive=$(realpath -- "$archive")
chmod 600 -- "$archive"
if [[ $EUID -eq 0 ]] && command -v apt-get >/dev/null; then
  apt-get -qq update
  DEBIAN_FRONTEND=noninteractive apt-get install -y tmux python3-venv
fi
command -v tmux >/dev/null || { echo "Install tmux and python3-venv first." >&2; exit 1; }
release_dir="$HOME/.local/share/homa-placement/$rev"
install -d -m 700 -- "$release_dir"
for name in register.py prepare.py status.py requirements.txt; do
  download=$(mktemp "$release_dir/.incoming.XXXXXXXX")
  curl -fsSL --retry 2 "$base_url/$name" -o "$download"
  mv -f -- "$download" "$release_dir/$name"
done

tmux new-session -A -s homa80 -c "$release_dir" bash -c '
  set -eu
  umask 077
  finish() { printf "\nPress Enter to close... "; read -r reply || true; }
  trap finish EXIT
  python3 -m venv .venv
  .venv/bin/python -m pip --isolated --disable-pip-version-check install --index-url https://pypi.org/simple -r requirements.txt
  .venv/bin/python prepare.py --funding "$1" --root "$2"
  .venv/bin/python register.py --execute --archive "$3"
' bash "$funding" "$root_address" "$archive"
