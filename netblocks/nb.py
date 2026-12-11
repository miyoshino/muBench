"""
NetBlocks（libnb.so）を Python から使うためのwrapper。

µBench からは次の2つを使う:
  呼ぶ側  : reply = nb.call(conn, b"request")
  呼ばれる側: nb.start_serving(handler)   （handler(要求の bytes) → 返事の bytes）
同じプロセスで両方を使える（呼ばれている途中で、さらに下流を call できる）。

仕組み:
  届いたものは、先頭1バイトの印で振り分ける（_on_event）。
    b"Q" + 中身 … 要求。要求の待ち行列に入れる → handler を実行し、b"R" + 返事 を送り返す
    b"R" + 中身 … 返事。call() に渡す
  受信を進める（poll する）のは「待っているスレッド自身」。
    call() は返事を待つ間、自分で poll する。serve のスレッドは、要求がないとき poll する。
  どのスレッドが poll しても同じ振り分けを通るので、handler の中で call() しても、その返事を受け取れる。
  （受信専用のスレッドを置くと、スレッド間の受け渡しで1往復が約10倍遅くなったため、この形にした）

ctypes の細かい設定（argtypes、in_dll、CFUNCTYPE）はこのファイルの中に閉じ込める。
"""
import collections
import ctypes
import socket
import threading
import time

READ_READY = 1  # nb_runtime.h の QUEUE_EVENT_READ_READY
MAX_MESSAGE = 1024  # 1回に受け取る最大バイト数

# メッセージの先頭に付ける印（1バイト）
REQUEST = b"Q"
REPLY = b"R"

# 1回に送れる中身の最大バイト数
#   = 1フレーム（linux_runtime.c の MAX_FRAME 1024）- ヘッダ（metadata.h の PP_HEADER_SIZE 22）- 印（1）
# これを超えると C 側が exit(1) でプロセスごと終了するので、送る前に Python で止める
MAX_PAYLOAD = 1024 - 22 - 1

# C のコールバックの型: void (*)(int event, nb__connection_t *conn)
CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)

# 全サービスで共通のアプリ番号（UDP のポート番号に相当）。相手の区別は ID（MAC）で行う
APP_ID = 8080

# routes を渡さないときの表（前の版のテスト用スクリプトが使う2台分）
DEFAULT_ROUTES = {0xC0000201: "02:00:00:31:00:00", 0xC0000202: "02:00:00:32:00:00"}


# ---- µBench 用：Pod の IP から ID と MAC を決める ----
# 名前 → IP は Kubernetes（Headless Service の DNS）が答える。IP → ID → MAC はこの計算で決める。
# 各 Pod の net1 の MAC も、initContainer（set_mac.py）が同じ計算で自分の IP から付ける。

def ip_id(ip):
    """"10.1.251.178" → ID 0x0A01FBB2（IPv4 の4バイトを、そのまま32bitの数にする）。"""
    return int.from_bytes(socket.inet_aton(ip), "big")


def id_mac(global_id):
    """ID 0x0A01FBB2 → "02:00:0a:01:fb:b2"（先頭 02:00 の後ろに ID の4バイトを並べる）。
    02 は「ローカルで決めたアドレス」の印。IP が違えば MAC も必ず違う。"""
    return "02:00:" + ":".join(f"{(global_id >> shift) & 0xFF:02x}" for shift in (24, 16, 8, 0))

class NetBlocks:
    def __init__(self, lib_path, interface, my_id, routes=None):
        """libnb.so を読み込み、NetBlocks を初期化する。
        routes は {ID: "MAC"} の辞書。自分と、やり取りする全員を入れる（初期化で自分の MAC を引くため、先に登録する）。"""
        self.lib = ctypes.CDLL(lib_path)
        lib = self.lib

        # 引数・戻り値の型（ポインタを 64bit のまま渡すため）
        lib.nb__establish.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, CALLBACK]
        lib.nb__establish.restype = ctypes.c_void_p
        lib.nb__send.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.nb__read.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.nb__linux_runtime_init.argtypes = [ctypes.c_char_p]
        lib.nb__add_route.argtypes = [ctypes.c_uint, ctypes.c_char_p]

        # ID → MAC の表を C 側（runtime/routing.c）に登録する
        for global_id, mac in (routes or DEFAULT_ROUTES).items():
            lib.nb__add_route(global_id, bytes.fromhex(mac.replace(":", "")))

        # 初期化: IF を開く → 自分の ID を設定 → プロトコルを初期化
        lib.nb__linux_runtime_init(interface.encode())
        ctypes.c_uint.in_dll(lib, "nb__my_host_id").value = my_id
        lib.nb__net_init()

        # C から呼ばれるコールバック。捨てられないよう self に持っておく
        self._callback = CALLBACK(self._on_event)

        # C の関数を同時に1つだけ呼ぶための鍵（C 側は複数スレッドから呼ばれることを想定していない）
        self._c_lock = threading.Lock()
        # call を同時に1つだけにするための鍵（返事に番号がなく、どの call への返事か区別できないため）
        self._call_lock = threading.Lock()

        # 返事の置き場所（_on_event → call() へ渡す）
        self._reply = None

        # 届いた要求の待ち行列（_on_event → serve のスレッドへ渡す）。中身は (conn, 要求の bytes)
        self._requests = collections.deque()
        self._handler = None

    # ---- 受信 ----

    def _poll(self):
        """受信を1回だけ進める（届いていれば、その中で _on_event が呼ばれる）。"""
        with self._c_lock:
            self.lib.nb__main_loop_step()

    def _on_event(self, event, conn):
        """データが届いたときに C から呼ばれる。ここでは振り分けるだけ（送信や重い処理はしない）。"""
        if event != READ_READY:
            return
        buf = ctypes.create_string_buffer(MAX_MESSAGE)
        n = self.lib.nb__read(conn, buf, MAX_MESSAGE)
        kind, body = buf.raw[:1], buf.raw[1:n]
        if kind == REQUEST:
            self._requests.append((conn, body))  # 要求 → serve のスレッドへ
        elif kind == REPLY:
            self._reply = body                   # 返事 → call() へ
        # どちらでもないものは捨てる

    # ---- 送信 ----

    def _send(self, conn, message):
        with self._c_lock:
            self.lib.nb__send(conn, message, len(message))

    def connect(self, peer_id, peer_app, my_app):
        """相手との接続を作って返す。要求も返事も、この接続の上でやり取りする。"""
        with self._c_lock:
            return self.lib.nb__establish(peer_id, peer_app, my_app, self._callback)

    def call(self, conn, data, timeout=10):
        """data を要求として送り、返事の bytes を返す。timeout 秒以内に届かなければ None。
        data が MAX_PAYLOAD を超えるときは送らずに ValueError を出す。"""
        if len(data) > MAX_PAYLOAD:
            raise ValueError(f"message too large: {len(data)} > {MAX_PAYLOAD} bytes")
        # 送ってから返事を受け取るまでを1組として、他のスレッドの call と重ならないようにする
        with self._call_lock:
            self._reply = None                       # 1. 前回の返事を消す
            self._send(conn, REQUEST + data)         # 2. 印を付けて送る
            deadline = time.monotonic() + timeout
            while self._reply is None:               # 3. 返事が届くまで、自分で受信を進める
                if time.monotonic() > deadline:      #    （途中で届いた要求は待ち行列に入る）
                    return None                      #    時間切れ
                self._poll()
            return self._reply                       # 4. 届いた返事を返す

    # ---- 呼ばれる側 ----

    def start_serving(self, handler):
        """要求が届くたびに handler(要求の bytes) を呼び、戻り値を返事として送り返すようにする。
        すぐに戻る（受信と処理は別スレッドで行う）。"""
        self._handler = handler
        threading.Thread(target=self._serve_loop, daemon=True).start()

    def _serve_loop(self):
        """serve のスレッド：要求がなければ受信を進め、あれば1つ取り出して handler を実行し、返事を送る。"""
        while True:
            if not self._requests:
                self._poll()                   # 要求がない → 受信を進める
                continue
            conn, body = self._requests.popleft()
            try:
                reply = self._handler(body)    # µBench の処理（中で call() してもよい）
            except Exception:
                reply = b"0"                   # 処理が失敗したら「失敗」を返す
            if len(reply) > MAX_PAYLOAD:
                reply = b"0"                   # 大きすぎる返事は送れないので「失敗」を返す
            self._send(conn, REPLY + reply)    # 要求が届いた接続に返す

    def serve(self, conn, handler):
        """（前の版との互換用）start_serving して、そのまま待ち続ける。conn は使わない。"""
        self.start_serving(handler)
        threading.Event().wait()
