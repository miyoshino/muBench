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
    python3 muBench/netblocks/nb_test.py s1 &       # s1 を裏で起動
    sleep 1
    python3 muBench/netblocks/nb_test.py s0         # s0 から3回呼ぶ
    kill $!                                         # s1 を止める
  '
"""
import os
import sys

from nb import NetBlocks

# libnb.so はこのファイルと同じフォルダの build/ にある
LIB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", "libnb.so")

# 2つのサービスの設定（routing.c の ID・MAC と合わせる）
S0 = {"interface": "v0", "id": 0xC0000201, "app": 8081}  # 192.0.2.1
S1 = {"interface": "v1", "id": 0xC0000202, "app": 8080}  # 192.0.2.2


def run_s0():
    """呼ぶ側: s1 に3回要求を送り、返事を表示する。"""
    nb = NetBlocks(LIB_PATH, S0["interface"], S0["id"])
    conn = nb.connect(S1["id"], S1["app"], S0["app"])  # 相手のID, 相手のアプリ, 自分のアプリ
    for i in range(3):
        reply = nb.call(conn, b"request %d" % i, timeout=3)
        print("s0 received:", reply, flush=True)  # 時間切れなら None


def handle(request):
    """s1 の処理本体。µBench では、ここで内部処理（run_internal_service）を呼ぶことになる。"""
    return b"s1 handled: " + request


def run_s1():
    """受ける側: 要求が届くたびに handle() を呼び、戻り値を返す（止めるまで続く）。"""
    nb = NetBlocks(LIB_PATH, S1["interface"], S1["id"])
    conn = nb.connect(S0["id"], S0["app"], S1["app"])
    nb.serve(conn, handle)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("s0", "s1"):
        print("Usage: python3 nb_test.py s0|s1")
        sys.exit(1)
    run_s0() if sys.argv[1] == "s0" else run_s1()
