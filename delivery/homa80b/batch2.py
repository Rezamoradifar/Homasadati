#!/usr/bin/env python3
"""Check or execute an explicitly approved second-cohort placement file on BSC."""
import argparse
import copy
import concurrent.futures
import fcntl
import getpass
import hashlib
import json
import re
import sys
from pathlib import Path

from eth_abi import encode, decode
from eth_utils import keccak, to_checksum_address

import core
import protocol
from core import Stop, require

COHORT_SHA = "f072c608edd66565209510e495d34f3e8ff1751478a8e6305279d4430a98341b"
DEADLINE = 1796866095
SCOPES = {"3071-3100": (3071, 3100), "3101-3150": (3101, 3150), "3071-3150": (3071, 3150)}


def address(value):
    require(isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{40}", value), "Invalid address.")
    value = to_checksum_address(value)
    require(value != core.ZERO, "An address is zero.")
    return value


def load_layout(path, expected):
    require(re.fullmatch(r"[a-fA-F0-9]{64}", expected), "Expected a SHA-256 layout fingerprint.")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected.lower(), "Layout file fingerprint mismatch.")
    config = json.loads(raw)
    root = address(config["root"])
    anchors = {}
    for entry in config["ancestors"]:
        addr = address(entry["address"])
        parent = address(entry["parent"]) if entry.get("parent") else None
        slot, member = entry.get("side"), entry.get("memberId")
        require(addr not in anchors and addr != parent, "Duplicate or circular external node.")
        require((member is None or type(member) is int and member > 0) and
                ((parent is None and slot is None and member is not None) or
                 (parent is not None and slot in ("Save", "Over"))), "External anchor needs an ID or defined ancestry.")
        anchors[addr] = dict(address=addr, parent=parent, side=slot, memberId=member)
    require(root in anchors and anchors[root]["memberId"] == 22677, "Missing root member 22677.")
    for addr in anchors:
        seen = set()
        current = addr
        while current is not None:
            require(current in anchors and current not in seen, "Incomplete or cyclic external ancestry.")
            seen.add(current)
            current = anchors[current]["parent"]
    rows = []
    slots = set()
    known = set(anchors)
    for row in config["rows"]:
        label = row["label"]
        addr, parent = address(row["address"]), address(row["parent"])
        slot = row["side"]
        sibling = address(row["sibling"]) if row.get("sibling") else None
        require(type(label) is int and label == 3071 + len(rows) and addr not in known, "Unexpected wallet order.")
        require(parent in known and (parent, slot) not in slots, "Duplicate placement or unknown earlier parent.")
        require((slot == "Save" and sibling is None) or
                (slot == "Over" and sibling is not None and sibling != addr and sibling != parent),
                "Over requires the exact first child's address.")
        rows.append(dict(label=label, address=addr, parent=parent, side=slot, sibling=sibling))
        known.add(addr)
        slots.add((parent,slot))
    require(len(rows) == 80, "Expected 80 second-cohort wallets.")
    fingerprint = hashlib.sha256("\n".join(r["address"].lower() for r in rows).encode()).hexdigest()
    require(fingerprint == COHORT_SHA, "Addresses differ from the original second cohort.")
    by_slot = {(r["parent"], r["side"]): r for r in rows}
    for r in rows:
        first = by_slot.get((r["parent"], "Save"))
        if r["side"] == "Over" and first is not None:
            require(first["address"] == r["sibling"] and first["label"] < r["label"], "Save/Over order mismatch.")
    return root, anchors, rows


def inspect_nodes(rpc, plan, addresses, tag):
    # Obtain every field from exactly the same recent block, even on non-archive public nodes.
    groups = []
    calls = []
    specs = [("club","User_Info_Global(address)"),("bridge","verified(address)"),("multicall","getEthBalance(address)")]
    for i in range(0,len(addresses),40):
        chunk = addresses[i:i+40]
        groups.append(chunk)
        for contract, signature in specs:
            subcalls = [(plan["contracts"][contract],core.asbytes(core.encode_call(signature,["address"],[a])))
                        for a in chunk]
            data = core.encode_call("tryAggregate(bool,(address,bytes)[])",["bool","(address,bytes)[]"],[True,subcalls])
            calls.append(("eth_call",[{"to":plan["contracts"]["multicall"],"data":data},tag]))
    parts = [calls[i:i+9] for i in range(0,len(calls),9)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        replies = [v for part in pool.map(lambda requests: protocol.rpc(rpc.url,requests),parts) for v in part]
    out = {}
    for i,chunk in enumerate(groups):
        fields = []
        for raw in replies[3*i:3*i+3]:
            items, = decode(["(bool,bytes)[]"],core.asbytes(raw))
            require(len(items)==len(chunk) and all(ok for ok,_ in items),"Incomplete pinned state result.")
            fields.append([v for _,v in items])
        out.update((addr,(core.node(node),decode(["bool"],flag)[0],decode(["uint256"],balance)[0]))
                   for addr,node,flag,balance in zip(chunk,*fields))
    return out

def external_chain(addr, anchors):
    while addr in anchors:
        yield anchors[addr]
        addr = anchors[addr]["parent"]


def check_external(entries, state):
    for entry in entries:
        node = state[entry["address"]][0]
        if not node["member"]:
            return f"external parent {entry['address']} is not registered"
        if entry["memberId"] and node["member"] != entry["memberId"]:
            return f"unexpected member ID for {entry['address']}"
        if entry["parent"]:
            branch = entry["side"].lower()
            parent = state[entry["parent"]][0]
            if node["parent"] != entry["parent"] or parent[branch] != entry["address"]:
                return f"external ancestry does not match at {entry['address']}"
    return None


def cohort_path(row, cohort, anchors):
    path = []
    parent = row["parent"]
    while parent in cohort:
        prev = cohort[parent]
        path.append(prev)
        parent = prev["parent"]
    return path, list(external_chain(parent, anchors))


def path_problem(row, cohort, anchors, states):
    path, external = cohort_path(row, cohort, anchors)
    issue = check_external(external, states)
    if issue:
        return issue
    for parent in path:
        if not core.correct_member(parent, states[parent["address"]][0], states[parent["parent"]][0]):
            return f"required position {parent['label']} is missing or on a different branch"
    return None


def fresh_proofs(plan, rows, height, block_hash, records=None):
    # The official list may omit a wallet. Expose that wallet and block its execution.
    if records is None:
        records = protocol.download_proofs([r["address"] for r in rows])
    admitted = []
    for row in rows:
        entry = records.get(row["address"].lower())
        if not entry:
            continue
        proof = [core.asbytes(v) for v in entry["proof"]]
        leaf = keccak(keccak(encode(["address"], [row["address"]])))
        for v in proof:
            require(len(v) == 32, "Invalid Merkle proof length.")
            leaf = keccak(b"".join(sorted((leaf,v))))
        require("0x"+leaf.hex() == plan["merkleRoot"], f"Published proof mismatch at {row['label']}.")
        row["verifyData"] = core.encode_call("Verify_For_Import(bytes32[])", ["bytes32[]"], [proof])
        admitted.append(row)
    if admitted:
        protocol.validate_onchain(dict(plan, rows=admitted), height, block_hash)
    return {r["address"] for r in admitted}


def readiness(rows, cohort, anchors, snapshot, admitted, ignore_balance=False):
    state = copy.deepcopy(snapshot)
    ready = []
    complete = []
    blocked = []
    for row in rows:
        addr = row["address"]
        own, verified, balance = state[addr]
        parent = state[row["parent"]][0]
        problem = path_problem(row, cohort, anchors, state)
        if own["member"]:
            if not problem and core.correct_member(row, own, parent):
                complete.append(row["label"])
            else:
                blocked.append((row["label"], problem or "existing placement differs"))
            continue
        if not problem and not core.available(row, parent):
            problem = "assigned slot or first sibling is not ready"
        if not problem and addr not in admitted:
            problem = "missing current proof in the official allowlist"
        if not problem and balance == 0 and not ignore_balance:
            problem = "unfunded"
        if problem:
            blocked.append((row["label"], problem))
            continue
        ready.append(row)
        own.update(member=1, parent=row["parent"])
        parent[core.side(row)] = addr
        parent["n"] += 1
    return ready, complete, blocked


def simulate_ready(plan, ready, state, height):
    if not ready:
        return
    def one(url):
        rpc = core.NodeRPC(url)
        price = int(rpc.request("eth_gasPrice", []), 16)
        steps, calls = [], []
        for row in ready:
            _, verified, balance = state[row["address"]]
            for stage in (["register"] if verified else ["verify","register"]):
                gas = core.affordable_gas(stage,price,balance)
                calls.append(dict(core.unsigned(plan,row,stage), gas=hex(gas), gasPrice=hex(price)))
                steps.append((row,stage))
                balance -= gas * price
        results = core.simulate(rpc, calls, hex(height))
        cost = sum(core.simulated_fee(out, tx, f"{r['label']} {stage}")
                   for (r,stage), out, tx in zip(steps,results,calls))
        return len(steps),core.amount(cost)
    for count,fee in protocol.both(one):
        print(f"Validated {count} remaining zero-value calls. Predicted gas fees: {fee} BNB.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="Fingerprint of the reviewed public placement file")
    parser.add_argument("--labels", choices=SCOPES, default="3071-3150")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--ready-only", action="store_true",
                        help="After reviewing all exclusions, authorize only the listed ready labels.")
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    require(not args.ready_only or args.execute, "--ready-only applies only to explicit execution.")
    require(not args.execute or (sys.stdin.isatty() and args.archive and args.archive.is_file()),
            "Execution requires a terminal and the local encrypted second-cohort archive.")
    root, anchors, all_rows = load_layout(args.plan,args.sha256)
    lo,hi = SCOPES[args.labels]
    selected = [r for r in all_rows if lo <= r["label"] <= hi]
    cohort = {r["address"]:r for r in all_rows}
    # Download the public proof file before choosing our block, to keep state reads within the RPC history.
    records = protocol.download_proofs([r["address"] for r in selected])
    height = protocol.common_height()
    views = protocol.both(lambda url: protocol.bridge_identity(url,height))
    require(views[0] == views[1], "Nodes disagree at the finalized block.")
    block_hash, merkle_root = views[0]
    plan = dict(root=root, contracts=protocol.CONTRACTS, hashes=protocol.CODE_HASHES,
                deadline=DEADLINE, merkleRoot=merkle_root)
    addresses = sorted(set(anchors)|set(cohort))
    def initial(url):
        rpc = core.NodeRPC(url)
        club = rpc.request("eth_getCode",[plan["contracts"]["club"],hex(height)])
        require(hashlib.sha256(core.asbytes(club)).hexdigest()==plan["hashes"]["club"],"Club runtime mismatch.")
        return inspect_nodes(rpc,plan,addresses,hex(height))
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        states_request = pool.submit(protocol.both, initial)
        admitted = fresh_proofs(plan,selected,height,block_hash,records)
        states = states_request.result()
    require(states[0] == states[1], "Different wallet or parent states at finalized block.")
    ready,complete,blocked = readiness(selected,cohort,anchors,states[0],admitted)
    structurally_ready,_,_ = readiness(selected,cohort,anchors,states[0],admitted,ignore_balance=True)
    print(f"Eligible on the current allowlist: {len(admitted)}/{len(selected)}. "
          f"Unregistered placements available in the selected order before checking gas: {len(structurally_ready)}.")
    print(f"BSC finalized {height}: {len(selected)} selected, {len(complete)} already placed, "
          f"{len(ready)} ready in sequence, {len(blocked)} unavailable.")
    if complete: print("Placed labels:", *complete)
    if ready: print("Ready labels:", *(r["label"] for r in ready))
    for label, reason in blocked:
        print(f"Wallet {label}: {reason}")
    simulate_ready(plan,ready,states[0],height)
    if not args.execute:
        return
    require(not blocked or args.ready_only,
            "Selected scope has blocked placements. Wait or explicitly review and choose --ready-only.")
    if not ready:
        if blocked:
            raise Stop("No remaining placement is ready to register.")
        print(f"All {len(complete)} selected positions already match the approved branches.")
        return
    lock_dir = Path.home() / ".local" / "share" / "homa-second-placement"
    lock_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    guard = (lock_dir / "registration.lock").open("a")
    try:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Stop("Another second-cohort placement runner is active.")
    print("Approved registration order:", *(r["label"] for r in ready))
    approved = [r["label"] for r in ready]
    if blocked:
        selection = hashlib.sha256(",".join(map(str,approved)).encode()).hexdigest()[:8]
        print(f"Only these {len(approved)} listed labels are authorized. Excluded labels will not be substituted.")
        phrase = f"REGISTER {len(approved)} READY {selection}"
    else:
        phrase = f"REGISTER {args.labels}"
    if input(f"Type {phrase} to authorize these positions: ").strip() != phrase:
        print("Cancelled.")
        return
    accounts = core.keys_from_archive(args.archive, getpass.getpass("Local archive password: ").encode(),
                                      [r["address"] for r in ready])
    rpc = core.choose_rpc(plan)
    for row in ready:
        path, external = cohort_path(row,cohort,anchors)
        needed = sorted({row["address"], row["parent"], *(p["address"] for p in path), *(p["parent"] for p in path),
                         *(p["address"] for p in external)})
        def recheck():
            state = inspect_nodes(rpc,plan,needed,rpc.head(plan))
            problem = path_problem(row,cohort,anchors,state)
            require(not problem, problem)
            require(not state[row["address"]][0]["member"] and core.available(row,state[row["parent"]][0]),
                    "Position or exact parent side changed before signing.")
        for stage in ["verify","register"]:
            core.send_step(rpc,plan,row,stage,accounts[row["address"].lower()], before_sign=recheck)
    final = protocol.common_height()
    states = protocol.both(lambda url: inspect_nodes(core.NodeRPC(url),plan,addresses,hex(final)))
    require(states[0] == states[1], "Finalized result differs across nodes.")
    expected_done = set(approved) | set(complete)
    confirmed_rows = [r for r in selected if r["label"] in expected_done]
    _,done,missing = readiness(confirmed_rows,cohort,anchors,states[0],admitted)
    require(not missing and set(done) == expected_done, "Final placement confirmation incomplete.")
    print(f"Confirmed {len(done)} reviewed positions at finalized block {final}; "
          f"{len(blocked)} previously excluded positions were untouched.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Stopped. Consult the most recent printed hash before resuming.")
    except (Stop, ValueError, OSError, TypeError, KeyError) as exc:
        # Never echo third-party decoding or archive exceptions that could include local secrets.
        raise SystemExit(str(exc) if isinstance(exc, Stop) else f"Stopped ({type(exc).__name__}).")
