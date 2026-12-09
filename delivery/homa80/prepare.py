#!/usr/bin/env python3
"""Rebuild the approved placement plan from a finalized funding receipt and public Merkle proofs."""
import argparse
import concurrent.futures
import fcntl
import hashlib
import json
import os
import tempfile
import urllib.request
from collections import defaultdict
from pathlib import Path

from eth_abi import decode
from eth_utils import keccak, to_checksum_address

from register import IMMUTABLE_PLAN_SHA, Stop, asbytes, encode_call, validate_plan
from status import ENDPOINTS, confirmed, rpc, require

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
                                                         "User-Agent": "HomaPlacement/1.0",
                                                         "Cache-Control": "no-cache", "Pragma": "no-cache"})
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


def render(root, placements, merkle_root):
    root = to_checksum_address(root)
    records = download_proofs([address for _, address, _, _ in placements])
    children = defaultdict(list)
    rows = []
    for label, address, parent, side in placements:
        address = to_checksum_address(address)
        parent = to_checksum_address(parent)
        siblings = children[parent]
        require(side == ("Over" if siblings else "Save"), "Invalid branch ordering.")
        proof = [asbytes(value) for value in records[address.lower()]["proof"]]
        require(all(len(sibling) == 32 for sibling in proof), "Malformed official Merkle proof.")
        rows.append({"label": label, "address": address, "parent": parent,
                     "sibling": siblings[0] if siblings else None,
                     "verifyData": encode_call("Verify_For_Import(bytes32[])",
                                               ["bytes32[]"], [proof])})
        siblings.append(address)
    plan = {"root": root, "contracts": CONTRACTS, "hashes": CODE_HASHES,
            "fundCodeKeccak": "65660051e320731a70b9ddcd5ec9fd4f565cf85e2f6caf0eb71589fb544b9996",
            "deadline": 1796866095,
            "merkleRoot": merkle_root, "rows": rows,
            "selectors": {s: keccak(text=s)[:4].hex() for s in SIGNATURES}}
    return validate_plan(plan)


def both(fn):
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        return list(pool.map(fn, ENDPOINTS))


def common_height():
    heads = both(lambda url: rpc(url, [("eth_chainId", []),
                                      ("eth_getBlockByNumber", ["finalized", False])]))
    require(all(int(chain, 16) == 56 and block for chain, block in heads), "BNB mainnet is unavailable.")
    return min(int(block["number"], 16) for _, block in heads)


def bridge_identity(url, height):
    tag = hex(height)
    calls = [("eth_chainId", []), ("eth_getBlockByNumber", [tag, False]),
             ("eth_getCode", [CONTRACTS["bridge"], tag]), ("eth_getCode", [CONTRACTS["multicall"], tag]),
             ("eth_call", [{"to": CONTRACTS["bridge"], "data": encode_call("merkleRoot()")}, tag])]
    chain, block, bridge, multicall, root = rpc(url, calls)
    require(int(chain, 16) == 56 and block and int(block["number"], 16) == height,
            "Finalized BSC block unavailable.")
    for name, code in (("bridge", bridge), ("multicall", multicall)):
        require(hashlib.sha256(asbytes(code)).hexdigest() == CODE_HASHES[name], f"Unexpected {name} runtime.")
    require(len(asbytes(root)) == 32 and int(root, 16) != 0, "Invalid bridge root response.")
    return block["hash"], root.lower()


def validate_onchain(plan, height, block_hash):
    rows = plan["rows"]
    requests = []
    for i in range(0, len(rows), 12):
        batch = []
        for row in rows[i:i + 12]:
            proof, = decode(["bytes32[]"], asbytes(row["verifyData"])[4:])
            calldata = encode_call("checkProofFor(address,bytes32[])", ["address", "bytes32[]"],
                                   [row["address"], proof])
            batch.append((CONTRACTS["bridge"], asbytes(calldata)))
        packed = encode_call("tryAggregate(bool,(address,bytes)[])", ["bool", "(address,bytes)[]"], [True, batch])
        requests.append(("eth_call", [{"to": CONTRACTS["multicall"], "data": packed}, hex(height)]))

    def verify_node(url):
        replies = rpc(url, requests + [("eth_getBlockByNumber", [hex(height), False])])
        require(replies[-1]["hash"] == block_hash, "Finalized BSC block mismatch.")
        for i, reply in enumerate(replies[:-1]):
            entries, = decode(["(bool,bytes)[]"], asbytes(reply))
            expected = rows[12*i:12*i+12]
            require(len(entries) == len(expected), "Incomplete on-chain proof checks.")
            for row, (ok, data) in zip(expected, entries):
                require(ok and data == (1).to_bytes(32, "big"),
                        f"Bridge rejected the proof for wallet {row['label']}.")
    both(verify_node)


def save_verified(plan, target):
    data = json.dumps(plan, separators=(",", ":"), ensure_ascii=False).encode()
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if target.is_symlink():
            raise ValueError("Local plan is a symbolic link.")
        old = validate_plan(json.loads(target.read_bytes())) if target.exists() else None
        if old is not None and old != plan:
            require(old["merkleRoot"] != plan["merkleRoot"], "A different local plan has the same root.")
        latest = common_height()
        view = both(lambda url: bridge_identity(url, latest))
        require(view[0] == view[1] and view[0][1] == plan["merkleRoot"],
                "Allowlist changed during preparation. Retry.")
        if old == plan:
            return
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
                os.replace(temp, target)
                os.fsync(directory)
            finally:
                temp.unlink(missing_ok=True)
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--funding", help="Funding transaction hash")
    source.add_argument("--from-plan", type=Path, help="An existing previously verified wallets.json")
    parser.add_argument("--root", help="Referral address for --funding")
    args = parser.parse_args()
    require(bool(args.funding) == bool(args.root), "--root is required only with --funding.")
    expected_hash = None
    if args.funding:
        txhash = args.funding.lower()
        root = to_checksum_address(args.root).lower()
        require(len(txhash) == 66 and txhash.startswith("0x") and len(asbytes(txhash)) == 32,
                "Invalid funding transaction hash.")
        height, (expected_hash, _, placements, _) = confirmed(txhash, root)
    else:
        old = validate_plan(json.loads(args.from_plan.read_bytes()))
        root = old["root"]
        placements = [(r["label"], r["address"], r["parent"], "Over" if r["sibling"] else "Save")
                      for r in old["rows"]]
        height = common_height()
    views = both(lambda url: bridge_identity(url, height))
    require(views[0] == views[1], "Nodes disagree on block or bridge root.")
    block_hash, live_root = views[0]
    require(expected_hash is None or block_hash == expected_hash, "Funding snapshot mismatch.")
    plan = render(root, placements, live_root)
    validate_onchain(plan, height, block_hash)
    save_verified(plan, Path.cwd() / "wallets.json")
    print(f"Prepared 80 placements. Both nodes accepted 80/80 proofs at finalized BSC block {height}.")
    print(f"Merkle root {live_root}. Immutable plan SHA-256 {IMMUTABLE_PLAN_SHA}.")


if __name__ == "__main__":
    try:
        main()
    except (Stop, ValueError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(f"Could not prepare the placement plan: {exc}")
