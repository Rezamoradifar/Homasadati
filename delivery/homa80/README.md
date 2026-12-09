# Homa placement status and registration

## Check the tree

Run with Python 3.9 or later. Provide the public funding transaction hash and sponsor address for this placement plan.

```sh
python3 status.py --funding "$FUNDING_TX" --root "$SPONSOR"
```

The checker reads both BSC nodes at the same finalized block. A registered wallet matches the plan when its recorded upline is correct and the upline's assigned Save or Over slot points back to the wallet. Proof verification and registration are counted separately. The status command runs after the registration window closes as well.

## Use the server launcher

From an Ubuntu or Debian SSH session, set REV to the full Git commit shown on the release, FUNDING_TX to the funding transaction hash, and SPONSOR to the root address. Check the current tree with the following commands.

```sh
curl -fsSLo server.sh "https://raw.githubusercontent.com/Rezamoradifar/Homasadati/$REV/delivery/homa80/server.sh"
bash server.sh status "$REV" "$FUNDING_TX" "$SPONSOR"
```

To register the remaining positions, upload the owner's encrypted BNB-100-Ordered-Private-Keys.zip to the personal server by SFTP. Supply its local path in the registration command.

```sh
bash server.sh register "$REV" "$FUNDING_TX" "$SPONSOR" "$HOME/homa80/BNB-100-Ordered-Private-Keys.zip"
```

The launcher prepares the plan from public network data, verifies the fixed placement assignments and the current official Merkle proofs, then simulates the remaining calls. Review the estimate on the server. Type REGISTER 80 and enter the archive password at its hidden prompt to authorize signing on that machine. Each address signs its own proof and registration. The program waits for the finalized receipt and checks the resulting branch before proceeding. A concurrent registration can take a branch between simulation and inclusion. The program stops when it detects a difference.

To return after disconnecting, run `tmux attach -t homa80`. If an earlier run stopped with an uncertain transaction result, check the last printed transaction hash before resuming.

## Refresh an existing ZIP installation

In the installed directory, download server.sh from the pinned release as above. The refresh command checks the official proofs against the bridge at a finalized block. It uses the original wallet, upline and branch assignments and the existing Python environment.

```sh
cd "$HOME/homa80"
bash server.sh refresh "$REV" --check
```

Omit `--check` to review the gas estimate and register after local confirmation. This command runs in the current terminal, including inside an existing tmux session. Leave the password in the interactive archive prompt. If the official allowlist rotates again, repeat the refresh to check eligibility before continuing.

On resume, the runner reads the membership and proof flags and skips completed steps. The preview simulates the remaining calls with their actual gas limits and the current gas price. The maximum combined fee per wallet is 0.0000125 BNB. After submission, the runner checks the printed hash until finalization and verifies the placement against finalized contract state.
