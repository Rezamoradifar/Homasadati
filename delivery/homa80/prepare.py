#!/usr/bin/env python3
"""Rebuild the approved placement plan from a finalized funding receipt and public Merkle proofs."""
import argparse
import hashlib
import json
import os
import tempfile
import urllib.request
from collections import defaultdict
from pathlib import Path

from eth_utils import keccak, to_checksum_address

from register import PLAN_SHA, encode_call

PROOFS_URL = "https://homanetclub.com/import/proofs.json"
CONTRACTS = {
    "club": "0xe3f781AeBE86f65f14f6cE54412Cb15CB86D4218",
    "bridge": "0x9a681b87Db1CDe37C72F88f9aD63180Ccf4E83AA",
    "disperse": "0xD152f549545093347A162Dce210e7293f1452150",
    "multicall": "0xcA11bde05977b3631167028862bE2a173976CA11",
}
CODE_HASHES = {
    "club": "c0c03770b6477e40db79e2927f303206f56ad66ecb33d0a37c448128c58c9e4b",
    "bridge": "86e50c67d6603f1ae0fb5460e663558f66d8108006b9f1875f301af6e5b6ad44",
    "disperse": "97ccd71dabf5edfc84c91a36e98a1baf488207d88d2794f5ff04961ab2a63ffe",
    "multicall": "2756d7c52baee85cacb504f6ee1df7aad6809ac8d94a4a111d76991f90d36d6e",
}
SIGNATURES = (
    "tryAggregate(bool,(address,bytes)[])", "User_Info_Global(address)", "verified(address)",
    "getEthBalance(address)", "disperseEther(address[],uint256[])", "_Import(address,address)",
    "merkleRoot()", "Verify_For_Import(bytes32[])",
)


def download_proofs(addresses):
    request = urllib.request.Request(PROOFS_URL, headers={"Accept": "application/json",
                                                         "User-Agent": "HomaPlacement/1.0"})
    limit = 48 * 1024 * 1024
    with urllib.request.urlopen(request, timeout=40) as response:
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Unexpected proof document size.")
    wanted = {addr.lower() for addr in addresses}
    records = {addr.lower(): row for addr, row in json.loads(payload).items() if addr.lower() in wanted}
    if set(records) != wanted:
        raise ValueError("Wallets missing from the official proof list.")
    return records


def render(root, placements):
    root = to_checksum_address(root)
    records = download_proofs([address for _, address, _, _ in placements])
    children = defaultdict(list)
    rows = []
    for label, address, parent, side in placements:
        address = to_checksum_address(address)
        parent = to_checksum_address(parent)
        siblings = children[parent]
        proof = [bytes.fromhex(value.removeprefix("0x")) for value in records[address.lower()]["proof"]]
        rows.append({"label": label, "address": address, "parent": parent,
                     "sibling": siblings[0] if siblings else None,
                     "verifyData": encode_call("Verify_For_Import(bytes32[])",
                                               ["bytes32[]"], [proof])})
        siblings.append(address)
    plan = {"root": root, "contracts": CONTRACTS, "hashes": CODE_HASHES,
            "fundCodeKeccak": "65660051e320731a70b9ddcd5ec9fd4f565cf85e2f6caf0eb71589fb544b9996",
            "deadline": 1796866095,
            "merkleRoot": "0x71da6e247f3c3ce11c3def90546631af813e4238362d7548fa162f74eee9fe57",
            "rows": rows, "selectors": {s: keccak(text=s)[:4].hex() for s in SIGNATURES}}
    result = json.dumps(plan, separators=(",", ":"), ensure_ascii=False).encode()
    if hashlib.sha256(result).hexdigest() != PLAN_SHA:
        raise ValueError("The reconstructed plan does not match the reviewed placement plan.")
    return result


def save_verified(data, target):
    if target.exists():
        if target.read_bytes() != data:
            raise ValueError("An existing local wallets.json differs from the verified plan.")
        return
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.link(temp, target)
        finally:
            temp.unlink(missing_ok=True)


def main():
    from status import confirmed
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--funding", required=True, help="Funding transaction hash")
    parser.add_argument("--root", required=True, help="Referral address")
    args = parser.parse_args()
    txhash = args.funding.lower()
    root = to_checksum_address(args.root).lower()
    if len(txhash) != 66 or not txhash.startswith("0x") or len(bytes.fromhex(txhash[2:])) != 32:
        raise ValueError("Invalid funding transaction hash.")
    height, (_, _, placements, _) = confirmed(txhash, root)
    data = render(root, placements)
    target = Path.cwd() / "wallets.json"
    save_verified(data, target)
    print(f"Prepared 80 placements from finalized BSC block {height}. Verified plan SHA-256: {PLAN_SHA}.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(f"Could not prepare the placement plan: {exc}")
