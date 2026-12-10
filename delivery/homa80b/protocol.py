"""Canonical BSC bridge, code and proof checks shared with the original verifier."""
import concurrent.futures
import hashlib
import json
import urllib.request

from eth_abi import decode, encode
from eth_utils import keccak
from core import RPC_URLS as ENDPOINTS, asbytes, encode_call, require

def rpc(url, calls):
    payload = [{"id": i, "jsonrpc": "2.0", "method": method, "params": params}
               for i, (method, params) in enumerate(calls, 1)]
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "BSC-placement-status/1.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        reply = json.load(response)
    by_id = {r["id"]: r for r in reply}
    require(len(by_id) == len(calls), "Missing RPC response")
    for item in by_id.values():
        require("result" in item, str(item.get("error", "RPC error"))[:200])
    return [by_id[i]["result"] for i in range(1, len(payload) + 1)]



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
    return records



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


