"""
initContainer で1回だけ動かす：自分の Pod の IP から MAC を計算し、net1 に付ける。

  POD_IP（Kubernetes の Downward API で渡す）→ nb.py の ip_id / id_mac → net1 の MAC

これで、他の Pod は「名前 → DNS で IP → 同じ計算で MAC」と求めるだけで、この Pod の net1 に届けられる。
MAC を変えるには NET_ADMIN の権限が要る。権限はこの initContainer にだけ付け、µBench 本体には付けない。
（将来は、この処理を macvlan の後に連結する自作の CNI プラグインに移す）

イメージに ip コマンドがないので、Linux の ioctl（SIOCSIFHWADDR）で直接 MAC を変える。
"""
import fcntl
import os
import socket
import struct

from nb import id_mac, ip_id

SIOCSIFHWADDR = 0x8924   # 「IF の MAC を変える」ioctl の番号（linux/sockios.h）
ARPHRD_ETHER = 1         # アドレスの種類：Ethernet

interface = os.environ.get("NB_INTERFACE", "net1")
mac = id_mac(ip_id(os.environ["POD_IP"]))

# struct ifreq：IF の名前（16バイト）＋ アドレスの種類（2バイト）＋ アドレス（14バイト。先頭6バイトが MAC）
ifreq = struct.pack("16sH14s", interface.encode(), ARPHRD_ETHER, bytes.fromhex(mac.replace(":", "")))
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    fcntl.ioctl(s, SIOCSIFHWADDR, ifreq)

actual = open(f"/sys/class/net/{interface}/address").read().strip()
print(f"POD_IP {os.environ['POD_IP']} -> {interface} MAC {actual}")
