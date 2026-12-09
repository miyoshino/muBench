"""
nb.py の動作確認。µBench の s0 → s1 と同じ形を、µBench なしで再現する。

  s0 役（呼ぶ側）  : nb.call() で要求を送り、返事を受け取る
  s1 役（受ける側）: nb.serve() で要求を待ち、handler で処理して返す

    s0 (v0, 192.0.2.1, app 8081) ──要求──▶ s1 (v1, 192.0.2.2, app 8080)
                                 ◀──返事──

使い方（リポジトリのルートで。veth の両端に s1 と s0 を置く）:
  unshare -rn sh -c '
    ip link add v0 type veth peer name v1
    ip link set v0 address 02:00:00:31:00:00 up     # s0 の MAC（routing.c）
    ip link set v1 address 02:00:00:32:00:00 up     # s1 の MAC
    python3 muBench/netblocks/nb_test_recieve.py &       # s1 を裏で起動
    sleep 1
    python3 muBench/netblocks/nb_test_serve.py         # s0 から3回呼ぶ
    kill $!                                         # s1 を止める
  '
"""
import os
import sys

from nb import NetBlocks
sys.path.append("/home/kobas/research/vsw-k8s/muBench/CustomFunctions")
from FixedLoader import fixed_loader

# libnb.so はこのファイルと同じフォルダの build/ にある
LIB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", "libnb.so")

# 2つのサービスの設定（routing.c の ID・MAC と合わせる）
S0 = {"interface": "v0", "id": 0xC0000201, "app": 8081}  # 192.0.2.1
S1 = {"interface": "v1", "id": 0xC0000202, "app": 8080}  # 192.0.2.2

def handle(request):
    # 1. fixed_loader を呼んで本文を作る（大きさは 500）
    # 2. 成功なら、先頭に b"1" を付けて「本文」と合わせて返す
    #    fixed_loader が例外を出したら（大きすぎるなど）、b"0" だけ返す
    try:
        body = fixed_loader({"response_bytes": 500})
        return b"1" + body.encode()  # 成功: b"1" + 本文
    except Exception as e:
        return b"0"  # 失敗: b"0" だけ返す


def run_s1():
    """受ける側: 要求が届くたびに handle() を呼び、戻り値を返す（止めるまで続く）。"""
    nb = NetBlocks(LIB_PATH, S1["interface"], S1["id"])
    conn = nb.connect(S0["id"], S0["app"], S1["app"])
    nb.serve(conn, handle)

if __name__ == "__main__":
    run_s1()