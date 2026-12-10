"""Show the owner's next Homa placement from finalized BSC state. All RPC requests are reads."""
import base64
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from Cryptodome.Cipher import AES

old = Path.home() / "homa10-01dafaf3105e"
sys.path.insert(0,str(old))
import core
import protocol
from register10 import inspect_nodes

ROOT="0xA8798C3a184e41F70cF2aE9517631D6358A0fe5d"
DEADLINE=1796866095
PACKET={'version': 1, 'iv': '0pIIixzfmKON2Q2-', 'ciphertext': 'SN164e4JupOM77Ffix86eEk53E4Mja1X2Susi4kqFmpBdHAzaaMPNeAmqQXIyjuX5UfeBszdqAl6af6f3SnJuChHDoiWXUMoLaFEOJ-4HOvpYoz274xPVTvckftSUzFtQzpyZr-MrhdTeTWWwl1t_m3WkrVImhT2onyt2m8OFnjT5FMXI9n1C2inbzbNPIsbPonidXf4TsSStJtRoyh2FWj79f_Mrf0WL9rypRy9lUZYFyFtQ__hn94gWMDZv-DKYRSjtggWARFmF4EyAsXiYVw-6JVOtZeTKWuWXswIAfZsuSb6oUvHTKP65VcYDnRxCanjf72ytjTiCrX0jtFbu08IwaKjBleb3aWsgI-NtYs_u7bJbp9CBvPlhrchzCy_SuaSD2G7D2gzf9YcArM_tv9hadRtiMYsx6kudS-MxFjkD6Q3XQv2x86FRT9bNdFCId-XTPeixySMLTYYXgXmRtegUFESwBwROkrakiGp63LBlkqf1T8UF2D7Q1lDBKoSEyj4T0ZiWemG5upp5UxgYy9lKBGPyQpU1JQTtVMWHU48usdFLHSCM6ZHWeCS4N-RMl0fG9W8knd5aBtGb-gJi0BioeBPm6tQOVBOg2_C8nvApjFg_heEc4SeoC6vKkyxmBX87IafTXO2PDIEc240KFWJvE8cMnbvwScMDH1Xoywniof1fuzxGuXAjFefUKdZuv9Vl2E7p9W5i7dNPOdt6cvj93NqYCwpjEGMLAw3VH5pFed-4oMNFbe-79DVAV2jSJQQsPyoyZ3XzhV3BuRqONidbTBx1nYe7jZnVe1Lezf5oqUgRT7TrZU1-l11566re7XAGTQmQbb1pdtvOGasQJtb8VgOHjgXVJTwLCUzN8f9wGx_kOs1Ql5CdJsL2FanPNsBgUiZmSdXdQbJgqpGfin7Ygws6QleBxrd83SR8zdKMSyAJQI0xJcsLOCx-Adu3pG8KTwXkemVrD2WQtgDcP0WnAKN5WAJXgFy3EPKZRO5_4BaGGnHIEpHpMuuN_GHtaPVswTgDWISshuYU497tGnfa-k4tYNFHFgu4ZmquI0UHkwSm-t19HOMJYsce4lDFSrn8t3bqhECANKTrE3ZdERDXLLzIaEIOTBk_VNpt598Rl9RrBCP75a_rLOHcv8UU66ZDqzxgKt7_sLZIM4hlGXb7DuUiIBEu_RUNEWOBbvFzmbiZBvno3VStInujC4iIF_CDaRYPyilwLF-Cpb872FEeJJhyrFife5fmQDYV4fW9hSg8R1clEiXCvIUp73Lc-F7MdqpuiN6UAHF6FVV0rWpvx6kvtiz'}
def b64(s):
    return base64.urlsafe_b64decode(s + "="*(-len(s)%4))

def addresses():
    key=b64(sys.argv[1])
    c=AES.new(key,AES.MODE_GCM,nonce=b64(PACKET['iv']))
    c.update(b'BNB/56/Hamed-1-20/replacement/2/v1')
    data=b64(PACKET['ciphertext'])
    wallets=json.loads(c.decrypt_and_verify(data[:-16],data[-16:]))['addresses']
    if len(wallets)!=20 or len(set(wallets))!=20 or hashlib.sha256('\n'.join(wallets).encode()).hexdigest()!='86d2ac8125af94c648f1fd2863827276f1eded78724be148b909734429056959':
        raise SystemExit('Wrong public address list.')
    return wallets

def read(wallets):
    height=protocol.common_height()
    def one(url):
        rpc=core.NodeRPC(url)
        b=rpc.request('eth_getBlockByNumber',[hex(height),False])
        return b['hash'],int(b['timestamp'],16),inspect_nodes(rpc,{'contracts':protocol.CONTRACTS},[ROOT,*wallets],hex(height))
    a,b=protocol.both(one)
    if a!=b: raise ValueError('Nodes disagree; retry.')
    _,stamp,states=a
    blocktime=datetime.fromtimestamp(stamp,ZoneInfo('Asia/Tehran')).strftime('%H:%M:%S')
    ready=sum(states[w][1] for w in wallets)
    funded=sum(states[w][2]>0 for w in wallets)
    if states[ROOT][0]['member']!=23544: raise ValueError('Parent 3150 is not the expected registered member.')
    parent=ROOT
    nextrow=None
    for i,w in enumerate(wallets,1):
        own,verified,balance=states[w]
        up=states[parent][0]
        if own['member']:
            if own['parent']!=parent or up['save']!=w:
                raise ValueError(f'Wallet {i} is registered in another position. Stop.')
        elif nextrow is None:
            if up['save']!=core.ZERO:raise ValueError(f'Left slot for wallet {i} is occupied. Stop.')
            nextrow=(i,w,parent,verified)
        parent=w
    done=sum(bool(states[w][0]['member']) for w in wallets)
    print(f'BSC {height} | Tehran {blocktime} | BNB present {funded}/20 | bridge verified {ready}/20 | correctly placed {done}/20',flush=True)
    if not nextrow or stamp>DEADLINE: return True
    i,w,up,verified=nextrow
    print(f'Next row {i} | Owner wallet: {w}\nYour New UpLine: {up}\nOwner action: '+('Write' if verified else 'Check Wallet, then Write')+' at https://homanetclub.com/import/',flush=True)
    return False

if __name__=='__main__':
    wallets=addresses()
    while True:
        if read(wallets) or '--watch' not in sys.argv: break
        time.sleep(8)
