"""Read-only poll of finalized BSC state before the separately confirmed terminal registration."""
import concurrent.futures
import sys
import time
from pathlib import Path

import batch2
import core
import protocol
from layout import DIGEST


def summarize(rows, states):
    complete = ready = 0
    waiting = []
    for row in rows:
        node, verified, balance = states[row["address"]]
        if node["member"]:
            complete += 1
            continue
        target = core.FEE_LIMIT["register"] + (0 if verified else core.FEE_LIMIT["verify"])
        if balance >= target:
            ready += 1
        else:
            waiting.append((row["label"], target - balance))
    return complete, ready, waiting


def inspect(rpcurl, tag, plan, addresses):
    rpc = core.NodeRPC(rpcurl)
    chain,block,club,multicall,bridge = protocol.rpc(rpcurl, [
        ("eth_chainId", []), ("eth_getBlockByNumber",[tag,False]),
        *[("eth_getCode",[plan["contracts"][name],tag]) for name in ("club","multicall","bridge")]])
    core.require(int(chain,16)==56 and block and block["number"]==tag, "Wait: unexpected finalized BSC head.")
    import hashlib
    for name,value in (("club",club),("multicall",multicall),("bridge",bridge)):
        core.require(hashlib.sha256(core.asbytes(value)).hexdigest()==plan["hashes"][name],
                     f"Wait: {name} runtime mismatch.")
    states = batch2.inspect_nodes(rpc,plan,addresses,tag)
    return block["hash"], int(block["timestamp"],16), states


def main():
    scope=sys.argv[1]
    lo,hi=batch2.SCOPES[scope]
    _,_,all_rows=batch2.load_layout(Path(__file__).with_name("placement.json"),DIGEST)
    rows=[row for row in all_rows if lo<=row["label"]<=hi]
    addresses=[row["address"] for row in rows]
    plan={"contracts":protocol.CONTRACTS,"hashes":protocol.CODE_HASHES}
    print("Waiting for finalized BNB funding. The wallet archive stays closed during this check.",flush=True)
    previous=None
    while True:
        core.require(time.time() < batch2.DEADLINE, "The registration window has closed.")
        try:
            height=protocol.common_height()
            snapshots=protocol.both(lambda url: inspect(url,hex(height),plan,addresses))
        except (OSError,ValueError,core.TransientRPC) as exc:
            print(f"Network read unavailable ({type(exc).__name__}); checking again.",flush=True)
            time.sleep(15)
            continue
        core.require(snapshots[0]==snapshots[1], "Funding snapshots disagree between BSC nodes. Rerun the check.")
        _, stamp, states = snapshots[0]
        core.require(abs(stamp-time.time()) < 120, "Wait: stale finalized BSC head or system clock.")
        core.require(stamp < batch2.DEADLINE, "The registration window has closed.")
        complete,ready,waiting = summarize(rows,states)
        progress=(complete,ready,tuple(waiting))
        if progress != previous:
            print(f"Block {height}: {complete} registered, {ready} funded for remaining stages, "
                  f"{len(waiting)} awaiting funds.",flush=True)
            previous=progress
        if not waiting:
            print("Funding check complete. Starting the placement and fee preview.",flush=True)
            return
        time.sleep(15)


if __name__=="__main__":
    try:
        main()
    except (core.Stop, KeyError, ValueError, OSError) as exc:
        raise SystemExit(str(exc) if isinstance(exc,core.Stop) else f"Funding check stopped ({type(exc).__name__}).")
