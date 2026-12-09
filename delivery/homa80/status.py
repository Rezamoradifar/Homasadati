#!/usr/bin/env python3
"""Read-only, two-node BSC placement audit; only Python's standard library is needed."""
import argparse
import concurrent.futures
import hashlib
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

ENDPOINTS = ("https://bsc-rpc.publicnode.com", "https://bsc-dataseed.bnbchain.org")
DISPERSE = "0xd152f549545093347a162dce210e7293f1452150"
CLUB = "0xe3f781aebe86f65f14f6ce54412cb15cb86d4218"
BRIDGE = "0x9a681b87db1cde37c72f88f9ad63180ccf4e83aa"
MULTICALL = "0xca11bde05977b3631167028862be2a173976ca11"
ZERO = "0x" + "0" * 40
UNIT = 12_500_000_000_000
PLAN_DIGEST = "90e7ed13e7a182ff06029274d3005586e1b318ffaf86bf81d9578c6c01caa150"
PARENTS = (
    0, 0, 1, 1, 2, 2, 3, 5, 4, 6, 3, 5, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14,
    7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25,
    26, 27, 28, 29, 30, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27,
    28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45,
    46, 47, 48,
)
LABELS = (*range(1, 31), *range(3001, 3051))


def require(ok, message):
    if not ok:
        raise ValueError(message)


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


def read_word(buf, offset):
    require(offset >= 0 and offset + 32 <= len(buf), "Truncated ABI response")
    return int.from_bytes(buf[offset:offset+32], "big")


def address(value):
    require(0 <= value < 2**160, "Invalid address encoding")
    return f"0x{value:040x}"


def funding_plan(tx, receipt, finalized_height, txhash, root):
    require(tx and receipt and tx["hash"].lower() == receipt["transactionHash"].lower() == txhash,
            "Could not verify the funding transaction")
    require(tx["blockHash"] == receipt["blockHash"] and int(receipt["status"], 16) == 1
            and int(receipt["blockNumber"], 16) <= finalized_height, "Funding has not finalized successfully")
    require(tx["from"].lower() == receipt["from"].lower() and tx["to"].lower() == receipt["to"].lower() == DISPERSE,
            "Unexpected funding sender or destination")
    raw = bytes.fromhex(tx["input"][2:])
    require(raw[:4].hex() == "e63d38ed", "Unexpected funding method")
    body = raw[4:]
    count = len(PARENTS)
    require(len(body) == 32 * (4 + 2 * count) and read_word(body, 0) == 64
            and read_word(body, 32) == (3 + count) * 32 and read_word(body, 64) == count
            and read_word(body, (3 + count)*32) == count, "Funding array dimensions differ")
    addresses = [address(read_word(body, (3+i)*32)) for i in range(count)]
    amounts = [read_word(body, (4+count+i)*32) for i in range(count)]
    require(len(set(addresses)) == count and ZERO not in addresses and root not in addresses
            and amounts == [UNIT] * count and sum(amounts) == int(tx["value"], 16), "Unexpected recipients or amounts")
    parents_seen = set()
    rows = []
    all_addresses = [root, *addresses]
    for label, child, index in zip(LABELS, addresses, PARENTS):
        parent = all_addresses[index]
        rows.append([label, child, parent, "Over" if parent in parents_seen else "Save"])
        parents_seen.add(parent)
    digest = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
    require(digest == PLAN_DIGEST, "Funding recipients or referral do not match the placement plan")
    return rows


def aggregate(target, selector, addresses):
    def w(value):
        return f"{value:064x}"
    calls = [w(int(target, 16)) + w(64) + w(36) + selector + w(int(a, 16)) + "00"*28 for a in addresses]
    count = len(calls)
    offsets = "".join(w(32*count + 160*i) for i in range(count))
    return {"to": MULTICALL, "data": "0xbce38bd7" + w(1) + w(64) + w(count) + offsets + "".join(calls)}


def decode_array(raw, count, words):
    buf = bytes.fromhex(raw[2:])
    require(read_word(buf, 0) == 32 and read_word(buf, 32) == count, "Invalid multicall length")
    items = []
    for i in range(count):
        start = 64 + read_word(buf, 64 + 32*i)
        require(read_word(buf, start) == 1, "A contract call failed")
        pos = start + read_word(buf, start + 32)
        require(read_word(buf, pos) == 32*words, "Unexpected contract output length")
        items.append(tuple(read_word(buf, pos + 32*(i+1)) for i in range(words)))
    return items


def snapshot(url, tag, txhash, root):
    block, tx, receipt = rpc(url, [("eth_getBlockByNumber", [tag, False]), ("eth_getTransactionByHash", [txhash]),
                                   ("eth_getTransactionReceipt", [txhash])])
    require(block and int(block["number"], 16) == int(tag, 16), "Finalized block unavailable")
    plan = funding_plan(tx, receipt, int(tag, 16), txhash, root)
    addresses = [root, *(row[1] for row in plan)]
    checks = [(CLUB, "d9cd57f3", 11), (BRIDGE, "0db065f4", 1), (MULTICALL, "4d2301cc", 1)]
    requests = [("eth_call", [aggregate(contract, method, addresses), tag]) for contract, method, _ in checks]
    funding_block, *results = rpc(url, [("eth_getBlockByNumber", [receipt["blockNumber"], False]), *requests])
    require(funding_block and funding_block["hash"] == receipt["blockHash"], "Funding receipt is not canonical")
    nodes, flags, balances = [decode_array(result, len(addresses), words)
                              for result, (_, _, words) in zip(results, checks)]
    require(all(v[0] in (0, 1) for v in flags), "Unexpected verification flag")
    state = {a: (data[0], address(data[8]), address(data[9]), address(data[10]), flag[0], balance[0])
             for a, data, flag, balance in zip(addresses, nodes, flags, balances)}
    return block["hash"], int(block["timestamp"], 16), plan, state


def confirmed(funding, root):
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        heads = list(pool.map(lambda url: rpc(url, [("eth_chainId", []),
                                                    ("eth_getBlockByNumber", ["finalized", False])]), ENDPOINTS))
        require(all(int(chain, 16) == 56 and block for chain, block in heads), "BNB mainnet is unavailable")
        height = min(int(block["number"], 16) for _, block in heads)
        snapshots = list(pool.map(lambda url: snapshot(url, hex(height), funding, root), ENDPOINTS))
    require(snapshots[0] == snapshots[1], "Nodes disagree at the same finalized block; retry")
    return height, snapshots[0]


def report(args):
    height, (block_hash, timestamp, plan, state) = confirmed(args.funding, args.root)
    root_id, _, save, over, _, _ = state[args.root]
    require(root_id > 0, "Referral is not a member")
    registered = correct = verified = funded = 0
    issues = []
    detail = []
    for label, wallet, parent, side in plan:
        member, actual_parent, _, _, proof, balance = state[wallet]
        verified += proof
        funded += balance > 0
        slot = state[parent][2 if side == "Save" else 3]
        if member:
            registered += 1
            if actual_parent == parent and slot == wallet:
                correct += 1
                status = "CORRECT"
            else:
                status = "MISMATCH"
                issues.append(f"{label}: expected {parent}/{side}, actual parent {actual_parent}, expected slot contains {slot}")
        else:
            status = "PROOF ONLY" if proof else "NOT REGISTERED"
            if slot != ZERO:
                issues.append(f"{label}: unregistered but expected {parent}/{side} contains {slot}")
        detail.append(f"wallet={label} member_id={member} side={side} status={status}")
    proof_only = sum(bool(state[wallet][4]) and not state[wallet][0] for _, wallet, _, _ in plan)
    local_time = datetime.fromtimestamp(timestamp, timezone(timedelta(hours=3, minutes=30)))
    print(f"Finalized BSC block {height} ({block_hash}) at {local_time.isoformat()} Tehran")
    print(f"Root member {root_id} | Save {save} | Over {over}")
    print(f"Registered {registered}/80 | correct {correct} | mismatched {registered - correct} | unregistered {80 - registered}")
    print(f"Proof verified {verified}/80 | proof only {proof_only} | positive BNB balance {funded}/80")
    for issue in issues:
        print("Placement discrepancy:", issue)
    if args.details:
        print("\n".join(detail))
    return 2 if issues else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--funding", required=True, help="Funding transaction hash")
    parser.add_argument("--root", required=True, help="Expected referral address")
    parser.add_argument("--details", action="store_true", help="List every wallet label, member ID and status")
    args = parser.parse_args()
    args.funding, args.root = args.funding.lower(), args.root.lower()
    require(re.fullmatch(r"0x[0-9a-f]{64}", args.funding) and re.fullmatch(r"0x[0-9a-f]{40}", args.root),
            "Invalid funding transaction hash or referral")
    return report(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError) as exc:
        sys.exit("Unable to verify live state: " + str(exc))
