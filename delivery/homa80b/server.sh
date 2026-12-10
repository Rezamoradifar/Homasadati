#!/usr/bin/env bash
# Install and launch the second-cohort placement runner from a pinned GitHub revision.
set -euo pipefail
umask 077
usage() {
  echo "Usage: bash server.sh check|register|register-ready|wait-register COMMIT [3071-3150|3071-3100|3101-3150] [local encrypted archive]" >&2
  exit 2
}
[[ $# -ge 2 && $# -le 4 ]] || usage
mode=$1
rev=$2
scope=${3:-3071-3150}
case "$mode" in check|register|register-ready|wait-register) ;; *) usage ;; esac
case "$scope" in 3071-3150|3071-3100|3101-3150) ;; *) usage ;; esac
[[ $rev =~ ^[0-9a-f]{40}$ ]] || usage

start_dir=$PWD
release_dir="$HOME/.local/share/homa-second-placement/releases/$rev"
if [[ $mode == check ]]; then
  [[ $# -le 3 ]] || usage
  archive=""
else
  [[ -t 0 ]] || { echo "Open this command in an interactive SSH terminal." >&2; exit 1; }
  if command -v tmux >/dev/null && tmux has-session -t '=homa80b' 2>/dev/null; then
    echo "Attaching to the existing second-cohort terminal."
    exec tmux attach-session -t '=homa80b'
  fi
  archive=${4:-}
  if [[ -z $archive ]]; then
    for folder in "$start_dir" "$HOME" "$HOME/homa80b" "$HOME/homa80"; do
      candidate="$folder/BNB-3071-3150-Keys.zip"
      if [[ -f $candidate && -r $candidate ]]; then archive=$candidate; break; fi
    done
  fi
  [[ -n $archive && -f $archive && -r $archive ]] || {
    echo 'Upload BNB-3071-3150-Keys.zip by SFTP to your server home, or pass its local path as the fourth argument.' >&2
    exit 1
  }
  archive=$(realpath -- "$archive")
  chmod 600 -- "$archive"
fi

if ! command -v python3 >/dev/null || ! python3 -c 'import venv,ensurepip' >/dev/null 2>&1 || { [[ $mode != check ]] && ! command -v tmux >/dev/null; }; then
  [[ $EUID -eq 0 ]] && command -v apt-get >/dev/null || {
    echo "Install python3, python3-venv and tmux on this server." >&2; exit 1;
  }
  apt-get -qq update
  DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv tmux
fi

install -d -m 700 -- "$release_dir"
stage=$(mktemp -d "$release_dir/.incoming.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
base="https://raw.githubusercontent.com/Rezamoradifar/Homasadati/$rev/delivery/homa80b"
for name in core.py batch2.py protocol.py requirements.txt layout.py placement.enc.b64 waitfunds.py run.sh; do
  curl -fsSL --retry 2 "$base/$name" -o "$stage/$name"
done
(
  cd -- "$stage"
  sha256sum --quiet -c - <<'HASHES'
5202259cda3f64b7ccbd45bcc1f33ae925d42eba9943f3318a8e07525cf21b93  core.py
2b9f762bb5698cfbc657298eb0b181db33268dc4bdf3ecaa1a7db9cec759ccf5  batch2.py
072bc1bff04f34e8c017b9c2e9de56500b9e99e320ced79ec2c4ea65da691a50  protocol.py
32be613f238d4580971f460d8f514be71b9059781353dd5505e4dc1516f5bd0f  requirements.txt
7e6ef7a07c05ca080da6bf7da9fd7b1b57a2676710291adccabf30a3300e1f41  layout.py
58e6d026db462aaedba1d343f93fc56c6c067443ff73a423a1b052f3a6f61704  placement.enc.b64
e7c4bf05fbedbc942373a4419b643725fbe8a498caf43319f89e0767499bbdbf  waitfunds.py
7542423e3e06ad40f29ea121dc78b3cb4f545afd4aa028f21122138cbbd95374  run.sh
HASHES
)
for name in core.py batch2.py protocol.py requirements.txt layout.py placement.enc.b64 waitfunds.py run.sh; do
  mv -f -- "$stage/$name" "$release_dir/$name"
done

if [[ $mode == check ]]; then
  bash "$release_dir/run.sh" "$mode" "$scope" "$archive" "$start_dir"
else
  tmux new-session -A -s homa80b -c "$release_dir" bash -c '
    set -u
    bash ./run.sh "$@"
    code=$?
    printf "\nBatch-two exit code: %s. Press Enter to close. " "$code"
    read -r reply || true
    exit "$code"
  ' bash "$mode" "$scope" "$archive" "$start_dir"
fi
