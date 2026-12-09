#!/usr/bin/env bash
# Fetch a pinned release. With "status", only the public blockchain reader runs.
set -euo pipefail
umask 077

usage() {
  echo "Usage: bash server.sh status|register <commit> <funding tx> <root address> [local encrypted archive]" >&2
  echo "       bash server.sh refresh <commit> [--check]   (run in an existing placement directory)" >&2
  exit 2
}

[[ $# -ge 2 ]] || usage
mode=$1
rev=$2
[[ $rev =~ ^[a-fA-F0-9]{40}$ ]] || usage
base_url="https://raw.githubusercontent.com/Rezamoradifar/Homasadati/$rev/delivery/homa80"
release_dir="$HOME/.local/share/homa-placement/$rev"

fetch_files() {
  install -d -m 700 -- "$release_dir"
  local name download
  for name in register.py prepare.py status.py requirements.txt; do
    download=$(mktemp "$release_dir/.incoming.XXXXXXXX")
    curl -fsSL --retry 2 "$base_url/$name" -o "$download"
    mv -f -- "$download" "$release_dir/$name"
  done
}

if [[ $mode == refresh ]]; then
  [[ $# -eq 2 || ( $# -eq 3 && $3 == --check ) ]] || usage
  old_dir=$PWD
  plan="$old_dir/wallets.json"
  python="$old_dir/.register-env/bin/python"
  archive="$old_dir/BNB-100-Ordered-Private-Keys.zip"
  [[ -s $plan && -x $python ]] || { echo "Run inside the ZIP installation containing wallets.json and .register-env." >&2; exit 1; }
  if [[ ${3:-} != --check ]]; then
    [[ -s $archive && -t 0 ]] || { echo "Open an interactive terminal in the folder containing the encrypted archive." >&2; exit 1; }
  fi
  exec 9>"$old_dir/.homa80-refresh.lock"
  flock -n 9 || { echo "Another refresh is active. Return to that terminal." >&2; exit 1; }
  fetch_files
  cd -- "$release_dir"
  "$python" prepare.py --from-plan "$plan"
  if [[ ${3:-} == --check ]]; then
    exec "$python" register.py --check
  fi
  exec "$python" register.py --execute --archive "$archive"
fi

[[ $# -ge 4 && $# -le 5 ]] || usage
funding=$3
root_address=$4
[[ $mode == status || $mode == register ]] || usage
[[ $funding =~ ^0x[a-fA-F0-9]{64}$ && $root_address =~ ^0x[a-fA-F0-9]{40}$ ]] || usage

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
fetch_files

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
