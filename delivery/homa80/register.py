#!/usr/bin/env python3
"""Verify the fixed Homa placement plan and optionally register it with a local encrypted key archive."""
import argparse
import csv
import getpass
import hashlib
import io
import json
import re
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pyzipper
from eth_abi import encode, decode
from eth_account import Account
from eth_utils import keccak, to_checksum_address

IMMUTABLE_PLAN_SHA = "b1d53349333023027bd62e91822ddc3d8715506bce6c7b29646330500335a03c"
RPC_URLS = ("https://bsc-rpc.publicnode.com", "https://bsc-dataseed.bnbchain.org")
FEE_LIMIT = {"verify": 3_350_000_000_000, "register": 9_150_000_000_000}
ZERO = "0x" + "0" * 40
NETWORK = 56
BNB = 10 ** 18


class Stop(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Stop(message)


def amount(value):
    return format(Decimal(value) / BNB, "f")


def asbytes(value):
    require(isinstance(value, str) and value.startswith("0x"), "Invalid hex data.")
    return bytes.fromhex(value[2:])


def encode_call(signature, types=(), values=()):
    return "0x" + (keccak(text=signature)[:4] + encode(types, values)).hex()


def validate_plan(plan):
    immutable = {k: v for k, v in plan.items() if k != "merkleRoot"}
    immutable["rows"] = [{k: v for k, v in row.items() if k != "verifyData"} for row in plan["rows"]]
    canonical = json.dumps(immutable, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    require(hashlib.sha256(canonical).hexdigest() == IMMUTABLE_PLAN_SHA, "Immutable placement plan mismatch.")
    require(isinstance(plan["merkleRoot"], str) and re.fullmatch(r"0x[0-9a-f]{64}", plan["merkleRoot"])
            and int(plan["merkleRoot"], 16) != 0, "Invalid Merkle root.")
    seen = {plan["root"]}
    children = defaultdict(list)
    require(len(plan["rows"]) == 80, "Wrong number of positions.")
    for row in plan["rows"]:
        address, parent = row["address"], row["parent"]
        require(address == to_checksum_address(address) and address not in seen and parent in seen,
                "Invalid address, duplicate, or parent order.")
        others = children[parent]
        require(len(others) < 2 and row["sibling"] == (others[0] if others else None), "Invalid branch.")
        data = asbytes(row["verifyData"])
        require(data[:4] == keccak(text="Verify_For_Import(bytes32[])")[:4], "Invalid proof function.")
        proofs, = decode(["bytes32[]"], data[4:])
        require(encode(["bytes32[]"], [proofs]) == data[4:], "Invalid proof encoding.")
        leaf = keccak(keccak(encode(["address"], [address])))
        for sibling in proofs:
            leaf = keccak(b"".join(sorted((leaf, sibling))))
        require(leaf == asbytes(plan["merkleRoot"]), "Invalid wallet proof.")
        seen.add(address)
        others.append(address)
    return plan


def load_plan():
    return validate_plan(json.loads(Path(__file__).with_name("wallets.json").read_bytes()))


class NodeRPC:
    def __init__(self, url):
        self.url = url

    def request(self, method, params):
        req = urllib.request.Request(self.url, data=json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "HomaPlacement/1.0"})
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.load(response)
        if "error" in result:
            raise Stop(f"{method} failed (RPC code {result['error'].get('code')}).")
        require(result.get("id") == 1 and "result" in result, "Invalid RPC response.")
        return result["result"]

    def head(self, plan):
        block = self.request("eth_getBlockByNumber", ["latest", False])
        stamp = int(block["timestamp"], 16)
        require(abs(time.time() - stamp) < 120, "RPC head or system clock is stale.")
        require(stamp < plan["deadline"], "The registration window has closed.")
        return block["number"]

    def contract_call(self, target, calldata, tag):
        return asbytes(self.request("eth_call", [{"to": target, "data": calldata}, tag]))

    def many(self, plan, target, signature, addresses, tag):
        calls = [(target, asbytes(encode_call(signature, ["address"], [addr]))) for addr in addresses]
        packed = encode_call("tryAggregate(bool,(address,bytes)[])", ["bool", "(address,bytes)[]"], [True, calls])
        result, = decode(["(bool,bytes)[]"], self.contract_call(plan["contracts"]["multicall"], packed, tag))
        require(len(result) == len(calls) and all(ok for ok, _ in result), "Multicall failed.")
        return [data for _, data in result]


def check_root(rpc, plan, tag):
    root = rpc.contract_call(plan["contracts"]["bridge"], encode_call("merkleRoot()"), tag)
    require(root == asbytes(plan["merkleRoot"]), "On-chain allowlist changed.")


def identity(rpc, plan):
    require(int(rpc.request("eth_chainId", []), 16) == NETWORK, "Wrong chain.")
    tag = rpc.head(plan)
    for name in ("bridge", "club", "multicall"):
        code = asbytes(rpc.request("eth_getCode", [plan["contracts"][name], tag]))
        require(hashlib.sha256(code).hexdigest() == plan["hashes"][name], "Contract mismatch: " + name)
    check_root(rpc, plan, tag)


def choose_rpc(plan):
    errors = []
    for url in RPC_URLS:
        rpc = NodeRPC(url)
        try:
            identity(rpc, plan)
            return rpc
        except (OSError, ValueError, Stop) as exc:
            errors.append(str(exc))
    raise Stop("No verified BSC RPC. " + " / ".join(errors))


def node(data):
    require(len(data) == 11 * 32, "Invalid node data.")
    words = [data[i:i + 32] for i in range(0, len(data), 32)]
    return dict(member=int.from_bytes(words[0], "big"), n=int.from_bytes(words[5], "big"),
                parent=to_checksum_address(words[8][-20:]), save=to_checksum_address(words[9][-20:]),
                over=to_checksum_address(words[10][-20:]))


def fetch_states(rpc, plan, addresses, tag):
    def many(target, sig):
        return rpc.many(plan, plan["contracts"][target], sig, addresses, tag)
    nodes = many("club", "User_Info_Global(address)")
    verified = many("bridge", "verified(address)")
    balances = many("multicall", "getEthBalance(address)")
    return {a: (node(n), decode(["bool"], flag)[0], decode(["uint256"], balance)[0])
            for a, n, flag, balance in zip(addresses, nodes, verified, balances)}


def side(row):
    return "over" if row["sibling"] else "save"


def correct_member(row, own, parent):
    return own["member"] > 0 and own["parent"] == row["parent"] and parent[side(row)] == row["address"]


def available(row, parent):
    return parent["member"] > 0 and parent[side(row)] == ZERO and (
        (parent["n"] == 0 and parent["over"] == ZERO) if row["sibling"] is None
        else (parent["n"] == 1 and parent["save"] == row["sibling"]))


def validate_tree(plan, states):
    require(states[plan["root"]][0]["member"] > 0, "Referral is not a member.")
    for row in plan["rows"]:
        own = states[row["address"]][0]
        parent = states[row["parent"]][0]
        branch = parent[side(row)]
        require(branch in (ZERO, row["address"]), f"Conflict at position {row['label']}.")
        if own["member"]:
            require(correct_member(row, own, parent), f"Position {row['label']} is already placed elsewhere.")
        else:
            require(branch == ZERO, f"Inconsistent state at position {row['label']}.")


def unsigned(plan, row, stage):
    register = stage == "register"
    return {"from": row["address"], "to": plan["contracts"]["club" if register else "bridge"],
            "data": encode_call("_Import(address,address)", ["address", "address"],
                                [row["parent"], row["address"]]) if register else row["verifyData"],
            "value": "0x0"}


def preview(rpc, plan):
    tag = rpc.head(plan)
    states = fetch_states(rpc, plan, [plan["root"]] + [row["address"] for row in plan["rows"]], tag)
    validate_tree(plan, states)
    steps = []
    for row in plan["rows"]:
        n, verified, _ = states[row["address"]]
        if n["member"]:
            continue
        if not verified:
            steps.append((row, "verify"))
        steps.append((row, "register"))
    if not steps:
        return {}, states
    gas_price = int(rpc.request("eth_gasPrice", []), 16)
    require(gas_price > 0, "Invalid gas price.")
    blocks = [{"calls": [dict(unsigned(plan, row, stage), gas=hex(300_000))
                         for row, stage in steps[i:i + 24]]} for i in range(0, len(steps), 24)]
    simulated = rpc.request("eth_simulateV1", [{"blockStateCalls": blocks, "validation": False}, tag])
    require(len(simulated) == len(blocks) and all(len(block["calls"]) == len(actual["calls"])
            for block, actual in zip(blocks, simulated)), "Incomplete registration simulation.")
    calls = [call for block in simulated for call in block["calls"]]
    costs = defaultdict(int)
    for (row, stage), call in zip(steps, calls):
        require(int(call["status"], 16) == 1, f"Simulation failed for {row['label']} {stage}.")
        cost = buffered_gas(int(call["gasUsed"], 16)) * gas_price
        require(0 < cost <= FEE_LIMIT[stage], f"Fee limit exceeded for {row['label']} {stage}.")
        costs[row["address"]] += cost
    for address, cost in costs.items():
        require(states[address][2] >= cost, f"Insufficient BNB for {address}.")
    print(f"Preview on BSC block {int(tag,16)}: {len(costs)} wallets, {len(steps)} transactions.")
    print(f"Estimated total with 3% gas buffer: {amount(sum(costs.values()))} BNB.")
    print(f"Maximum per wallet: {amount(sum(FEE_LIMIT.values()))} BNB. All transaction values: 0 BNB.")
    return dict(costs), states


def buffered_gas(estimate):
    require(0 < estimate <= 300_000, "Invalid or excessive gas estimate.")
    return (estimate * 103 + 99) // 100


def keys_from_archive(path, password, wanted):
    wanted = {a.lower() for a in wanted}
    result = {}
    with pyzipper.AESZipFile(path) as archive:
        entries = [item for item in archive.infolist() if item.filename.rsplit("/", 1)[-1]
                   == "BNB-100-Wallets-and-Keys.csv"]
        require(len(entries) == 1, "Expected BNB-100-Wallets-and-Keys.csv inside the archive.")
        item = entries[0]
        require(item.flag_bits & 1 and 0 < item.file_size < 500_000, "Unexpected archive entry.")
        with archive.open(item, pwd=password) as raw:
            csvrows = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
            columns = next(csvrows, [])
            normalized = [re.sub("[^a-z]", "", cell.lower()) for cell in columns]
            def column(aliases):
                matches = [i for i, n in enumerate(normalized) if n in aliases]
                require(len(matches) == 1, "Missing or ambiguous address or key CSV column.")
                return matches[0]
            address_col = column({"address", "publicaddress", "walletaddress", "publicwalletaddress"})
            key_col = column({"privatekey", "walletprivatekey", "privatekeyhex", "key"})
            for cells in csvrows:
                if not cells:
                    continue
                require(len(cells) > max(address_col, key_col), "Incomplete archive row.")
                address = cells[address_col].strip().lower()
                if address not in wanted:
                    continue
                key = cells[key_col].strip().removeprefix("0x")
                require(re.fullmatch("[a-fA-F0-9]{64}", key) is not None, "Invalid key in archive.")
                account = Account.from_key(bytes.fromhex(key))
                require(account.address.lower() == address and address not in result, "Address or duplicate key mismatch.")
                result[address] = account
    require(result.keys() == wanted, "The archive does not contain every required wallet.")
    return result


def wait_final(rpc, txhash):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        receipt = rpc.request("eth_getTransactionReceipt", [txhash])
        if receipt:
            require(receipt["transactionHash"].lower() == txhash.lower(), "Receipt hash mismatch.")
            require(int(receipt["status"], 16) == 1, "Transaction reverted; check its receipt before continuing.")
            final = rpc.request("eth_getBlockByNumber", ["finalized", False])
            if int(final["number"], 16) >= int(receipt["blockNumber"], 16):
                block = rpc.request("eth_getBlockByNumber", [receipt["blockNumber"], False])
                require(block["hash"] == receipt["blockHash"], "Receipt is not on the finalized chain.")
                return receipt
        time.sleep(2)
    raise Stop("Receipt is not finalized yet. Check the printed transaction hash before resuming.")


def send_step(rpc, plan, row, stage, account):
    address = row["address"]
    tag = rpc.head(plan)
    mx = fetch_states(rpc, plan, [address, row["parent"]], tag)
    own, verified, balance = mx[address]
    parent = mx[row["parent"]][0]
    if own["member"]:
        require(correct_member(row, own, parent), "Unexpected existing placement.")
        return
    require(available(row, parent), f"Assigned branch for {row['label']} is unavailable.")
    if stage == "verify" and verified:
        return
    require(stage == "verify" or verified, "Proof not yet accepted.")
    base = unsigned(plan, row, stage)
    require(account.address == address, "Signer mismatch.")
    nonce = int(rpc.request("eth_getTransactionCount", [address, "latest"]), 16)
    pending = int(rpc.request("eth_getTransactionCount", [address, "pending"]), 16)
    require(nonce == pending, "Existing pending transaction. Wait before resuming.")
    price = int(rpc.request("eth_gasPrice", []), 16)
    rpc.request("eth_call", [base, "latest"])
    gas = buffered_gas(int(rpc.request("eth_estimateGas", [base]), 16))
    total = gas * price
    require(0 < total <= FEE_LIMIT[stage] and total <= balance, "Fee limit exceeded or insufficient balance.")
    check_root(rpc, plan, rpc.head(plan))
    signed = account.sign_transaction({"chainId": NETWORK, "nonce": nonce, "gasPrice": price, "gas": gas,
                                       "to": base["to"], "value": 0, "data": base["data"]})
    txhash = "0x" + bytes(signed.hash).hex()
    print(f"{row['label']} {stage} https://bscscan.com/tx/{txhash}", flush=True)
    try:
        submitted = rpc.request("eth_sendRawTransaction", ["0x" + bytes(signed.raw_transaction).hex()])
        require(submitted.lower() == txhash, "Transaction ID mismatch.")
    except Exception as exc:
        raise Stop("Broadcast status is uncertain. Check the printed transaction hash before resuming.") from exc
    receipt = wait_final(rpc, txhash)
    require(receipt["from"].lower() == address.lower() and receipt["to"].lower() == base["to"].lower(),
            "Receipt sender or destination mismatch.")
    require(int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16) <= FEE_LIMIT[stage],
            "Unexpected receipt cost.")
    locked = fetch_states(rpc, plan, [address, row["parent"]], receipt["blockNumber"])
    if stage == "verify":
        require(locked[address][1], "Final proof status mismatch.")
    else:
        require(correct_member(row, locked[address][0], locked[row["parent"]][0]),
                "Final registration or branch mismatch.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Read-only simulation (default).")
    mode.add_argument("--execute", action="store_true", help="Sign on this computer and submit to BSC mainnet.")
    parser.add_argument("--archive", type=Path, help="Local encrypted BNB-100-Ordered-Private-Keys.zip.")
    args = parser.parse_args()
    require(not args.execute or (sys.stdin.isatty() and args.archive and args.archive.is_file()),
            "For execution, use an interactive terminal and --archive pointing to the encrypted ZIP.")
    plan = load_plan()
    rpc = choose_rpc(plan)
    costs, before = preview(rpc, plan)
    if not costs:
        print("All 80 placements already match the specified tree.")
        return
    if not args.execute:
        print("Read-only verification complete.")
        return
    print(f"Root {plan['root']}. Eligible signers: {len(costs)}. Fixed chain ID 56.")
    print("This will register every remaining position and pay gas from its own wallet.")
    if input("Type REGISTER 80 to proceed: ").strip() != "REGISTER 80":
        print("Cancelled.")
        return
    password = getpass.getpass("Local archive password: ").encode()
    try:
        accounts = keys_from_archive(args.archive, password, costs)
    finally:
        del password
    for row in plan["rows"]:
        address = row["address"]
        if address not in costs:
            continue
        account = accounts.pop(address.lower())
        for stage in ("verify", "register"):
            send_step(rpc, plan, row, stage, account)
    tag = rpc.request("eth_getBlockByNumber", ["finalized", False])["number"]
    completed = fetch_states(rpc, plan, [plan["root"]] + [row["address"] for row in plan["rows"]], tag)
    validate_tree(plan, completed)
    require(all(completed[row["address"]][0]["member"] for row in plan["rows"]), "Incomplete registration.")
    print(f"Confirmed all 80 parent and side assignments at finalized BSC block {int(tag,16)}.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped. Check the last printed transaction before resuming.", file=sys.stderr)
        sys.exit(130)
    except (Stop, OSError, ValueError, RuntimeError, EOFError) as error:
        # Never echo third-party exceptions from a signer or encrypted archive.
        print(str(error) if isinstance(error, Stop) else "Read, unlock or network operation failed. "
              "Check the archive, connection and any printed transaction before resuming.", file=sys.stderr)
        sys.exit(1)
