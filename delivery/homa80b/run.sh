#!/usr/bin/env bash
set -euo pipefail
umask 077
mode=$1
scope=$2
archive=$3
start_dir=$4
cd -- "$(dirname -- "$0")"

# A separate revision directory and lock keep concurrent setup and first-cohort files independent.
exec 9>.setup.lock
flock -x 9
py="./.venv/bin/python"
if [[ ! -x $py ]]; then python3 -m venv .venv; fi
if ! "$py" -c 'from importlib.metadata import version; import eth_abi,eth_account,pyzipper,Cryptodome.Cipher.AES; assert version("eth-account") == "0.13.7" and version("pyzipper") == "0.3.6"' 2>/dev/null; then
  "$py" -m pip --isolated --disable-pip-version-check install --index-url https://pypi.org/simple -r requirements.txt
fi
inputs=()
for folder in "$start_dir" "$HOME" "$HOME/homa80b" "$HOME/homa80"; do
  inputs+=("$folder/placement.json" "$folder/homa80b/placement.json" "$folder/Homa-Batch2-3071-3150.zip")
done
"$py" layout.py "${inputs[@]}"
flock -u 9
exec 9>&-

args=(--plan ./placement.json --sha256 4cade442ec482f3a8ebab0cf9db79682ee3fe6a0264aeac1e9cf354d3c34eb09 --labels "$scope")
case "$mode" in
  check) ;;
  wait-register)
    "$py" -u ./waitfunds.py "$scope"
    args+=(--execute --archive "$archive");;
  register) args+=(--execute --archive "$archive");;
  register-ready) args+=(--execute --ready-only --archive "$archive");;
  *) exit 2;;
esac
exec "$py" -u ./batch2.py "${args[@]}"
