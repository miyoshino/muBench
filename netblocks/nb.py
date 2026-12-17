"""
NetBlocks（libnb.so）を Python から使うためのwrapper。RPC モジュール入りのスタック（schedules/rpc-oe.cpp）用。

µBench からは次の2つを使う:
  呼ぶ側  : ok, body = nb.call(conn, b"request")   （時間切れなら None）
  呼ばれる側: nb.start_serving(handler)             （handler(要求の bytes) → 返事の bytes。例外なら失敗を返す）
同じプロセスで両方を使える（呼ばれている途中で、さらに下流を call できる）。

RPC の仕組みは NetBlocks の RPC モジュール（C の生成コード）が持つ:
  - ヘッダに要求の番号（req_id）が入り、返事は番号で「待っている呼び出し」に渡される
    → 返事の取り違えがなく、複数のスレッドが同時に call できる。遅れて届いた古い返事は捨てられる
  - 状態（成功 / エラー）もヘッダで運ぶ
  - 待ち受けの接続（相手を指定しない接続）があれば、知らない相手からの要求も受け付ける
    （呼んでくる相手と、前もって接続しておかなくてよい）

受信を進める（poll する）のは「待っているスレッド自身」（前の版と同じ）。
  call() は返事を待つ間、serve のスレッドは要求がない間、自分で poll する。
  （受信専用のスレッドを置くと、スレッド間の受け渡しで1往復が約10倍遅くなったため）

ctypes の細かい設定（argtypes、in_dll、CFUNCTYPE）はこのファイルの中に閉じ込める。
"""
import collections
import ctypes
import itertools
import socket
import threading
import time

# nb_runtime.h の値
QUEUE_EVENT_RPC_ACCEPTED = 3   # 待ち受けの接続が、知らない相手との接続を作った
RPC_OK = 0                     # 状態：成功
RPC_APP_ERROR = 2              # 状態：処理が失敗した（handler の例外）
RPC_BUSY = -1                  # 接続の要求の枠（32個）が全部使用中

RPC_METHOD = 1                 # µBench が使うメソッドの番号（「要求を処理する」の1つだけ）
WILDCARD_ID = 0                # 待ち受けの接続の相手（nb__wildcard_host_identifier）

# 1回に送れる中身の最大バイト数
#   = 1フレーム（linux_runtime.c の MAX_FRAME 1024）- ヘッダ（rpc-oe の metadata.h の PP_HEADER_SIZE 26）
# これを超えると C 側が exit(1) でプロセスごと終了するので、送る前に Python で止める
MAX_PAYLOAD = 1024 - 26

# C から呼ばれる関数の型
#   接続のイベント       : void (*)(int event, nb__connection_t *conn)
#   要求を受け取る関数   : void (*)(nb__connection_t *c, unsigned req_id, char *req, int len)
#   返事を受け取る関数   : void (*)(void *user, char *resp, int len, int status)
CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)
HANDLER = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_int)
CONTINUATION = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)

# 全サービスで共通のアプリ番号（UDP のポート番号に相当）。相手の区別は MAC で行う
APP_ID = 8080

# routes を渡さないときの表（前の版のテスト用スクリプトが使う2台分）
DEFAULT_ROUTES = {0xC0000201: "02:00:00:31:00:00", 0xC0000202: "02:00:00:32:00:00"}


# ---- µBench 用：Pod の IP から ID と MAC を決める ----
# 名前 → IP は Kubernetes（Headless Service の DNS）が答える。IP → ID → MAC はこの計算で決める。
# 各 Pod の net1 の MAC も、initContainer（set_mac.py）が同じ計算で自分の IP から付ける。
# NetBlocks（C）には、ID ではなく MAC そのもの（mac_host_id）を渡す。ID → MAC の変換は Python だけで行う。

def ip_id(ip):
    """"10.1.251.178" → ID 0x0A01FBB2（IPv4 の4バイトを、そのまま32bitの数にする）。"""
    return int.from_bytes(socket.inet_aton(ip), "big")


def id_mac(global_id):
    """ID 0x0A01FBB2 → "02:00:0a:01:fb:b2"（先頭 02:00 の後ろに ID の4バイトを並べる）。
    02 は「ローカルで決めたアドレス」の印。IP が違えば MAC も必ず違う。"""
    return "02:00:" + ":".join(f"{(global_id >> shift) & 0xFF:02x}" for shift in (24, 16, 8, 0))


def mac_host_id(mac):
    """"02:00:0a:01:fb:b2" → NetBlocks に渡す相手の番号（64bit の数）。
    MAC の6バイトを、届いたフレームの並びのまま little-endian で詰める。
    生成コードは、この数をメモリの並びのままヘッダの宛先・送り元 MAC の欄に書き、
    受信時も同じ形で読む。そのため、accept で読んだ送り元 MAC をそのまま相手の番号に使える。"""
    return int.from_bytes(bytes.fromhex(mac.replace(":", "")), "little")


class NetBlocks:
    def __init__(self, lib_path, interface, my_id, routes=None):
        """libnb.so を読み込み、NetBlocks を初期化する。
        my_id と connect() の peer_id は ID（µBench では IP の4バイト）。C には MAC に直して渡す。
        routes は {ID: "MAC"} の辞書（決まった MAC を使いたい相手だけ。ほかは id_mac で計算する）。"""
        self.lib = ctypes.CDLL(lib_path)
        lib = self.lib

        # 引数・戻り値の型（ポインタを 64bit のまま渡すため）
        lib.nb__establish.argtypes = [ctypes.c_uint64, ctypes.c_uint, ctypes.c_uint, CALLBACK]
        lib.nb__establish.restype = ctypes.c_void_p
        lib.nb__linux_runtime_init.argtypes = [ctypes.c_char_p]
        lib.nb__rpc_register.argtypes = [ctypes.c_uint, HANDLER]
        lib.nb__rpc_call_raw.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_char_p, ctypes.c_int,
                                         ctypes.c_void_p, ctypes.c_void_p]
        lib.nb__rpc_call_raw.restype = ctypes.c_int
        lib.nb__rpc_respond.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_char_p, ctypes.c_int]
        lib.nb__rpc_respond_error.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int]

        # 決まった MAC を使う相手の表（host_id で使う）
        self._routes = dict(routes or DEFAULT_ROUTES)

        # 初期化: IF を開く → 自分の MAC を設定 → プロトコルを初期化
        lib.nb__linux_runtime_init(interface.encode())
        ctypes.c_uint64.in_dll(lib, "nb__my_host_id").value = self.host_id(my_id)
        lib.nb__net_init()

        # C から呼ばれる関数。捨てられないよう self に持っておく
        self._callback = CALLBACK(self._on_event)
        self._continuation = CONTINUATION(self._on_reply)
        self._continuation_ptr = ctypes.cast(self._continuation, ctypes.c_void_p)
        self._handler_c = HANDLER(self._on_request)

        # C の関数を同時に1つだけ呼ぶための鍵（C 側は複数スレッドから呼ばれることを想定していない）
        self._c_lock = threading.Lock()

        # 返事の置き場所。call() ごとに番号（token）を振り、_on_reply がその番号の所に入れる
        self._tokens = itertools.count(1)
        self._replies = {}

        # 届いた要求の待ち行列（_on_request → serve のスレッドへ渡す）。中身は (接続, req_id, 要求の bytes)
        self._requests = collections.deque()
        self._handler = None

    # ---- 受信（どれも nb__main_loop_step の中で、C から呼ばれる） ----

    def _poll(self):
        """受信を1回だけ進める（届いていれば、その中で _on_reply / _on_request が呼ばれる）。"""
        with self._c_lock:
            self.lib.nb__main_loop_step()

    def _on_event(self, event, conn):
        """接続のイベント。QUEUE_EVENT_RPC_ACCEPTED（知らない相手を受け付けた）は、知らせるだけなので何もしない。"""

    def _on_reply(self, user, resp, length, status):
        """返事が届いた。user は call() が渡した番号。resp はこの関数の中でだけ有効なので、コピーする。"""
        token = user or 0
        if token in self._replies:                      # 時間切れで諦めた call への返事なら捨てる
            body = ctypes.string_at(resp, length) if resp else b""
            self._replies[token] = (status == RPC_OK, body)

    def _on_request(self, conn, req_id, req, length):
        """要求が届いた。ここでは中身をコピーして待ち行列に入れるだけ（返事は serve のスレッドが送る）。"""
        self._requests.append((conn, req_id, ctypes.string_at(req, length)))

    # ---- 呼ぶ側 ----

    def host_id(self, global_id):
        """ID → NetBlocks に渡す番号（MAC）。表にあればその MAC、なければ id_mac で計算した MAC。"""
        return mac_host_id(self._routes.get(global_id) or id_mac(global_id))

    def connect(self, peer_id, peer_app, my_app):
        """相手（ID）との接続を作って返す。"""
        with self._c_lock:
            return self.lib.nb__establish(self.host_id(peer_id), peer_app, my_app, self._callback)

    def call(self, conn, data, timeout=10):
        """data を要求として送り、(成功したか, 返事の bytes) を返す。timeout 秒以内に届かなければ None。
        data が MAX_PAYLOAD を超えるときは送らずに ValueError を出す。複数のスレッドから同時に呼んでよい。"""
        if len(data) > MAX_PAYLOAD:
            raise ValueError(f"message too large: {len(data)} > {MAX_PAYLOAD} bytes")
        token = next(self._tokens)
        self._replies[token] = None                     # 1. 返事の置き場所を用意する
        with self._c_lock:                              # 2. 送る（返事は _on_reply が token の所に入れる）
            req_id = self.lib.nb__rpc_call_raw(conn, RPC_METHOD, data, len(data),
                                               self._continuation_ptr, token)
        if req_id == RPC_BUSY:
            del self._replies[token]
            raise RuntimeError("NetBlocks RPC: all request slots of the connection are in flight")
        deadline = time.monotonic() + timeout
        while self._replies[token] is None:             # 3. 返事が届くまで、自分で受信を進める
            if time.monotonic() > deadline:
                del self._replies[token]                #    時間切れ（後から届いた返事は捨てられる）
                return None
            self._poll()
        return self._replies.pop(token)                 # 4. (成功したか, 返事)

    # ---- 呼ばれる側 ----

    def start_serving(self, handler, app_id=APP_ID):
        """要求が届くたびに handler(要求の bytes) を呼び、戻り値を返事として送り返すようにする。
        待ち受けの接続も作るので、前もって接続していない相手からの要求も受け付ける。すぐに戻る。"""
        self._handler = handler
        with self._c_lock:
            self.lib.nb__rpc_register(RPC_METHOD, self._handler_c)
            self._listener = self.lib.nb__establish(WILDCARD_ID, 0, app_id, self._callback)
        threading.Thread(target=self._serve_loop, daemon=True).start()

    def _serve_loop(self):
        """serve のスレッド：要求がなければ受信を進め、あれば1つ取り出して handler を実行し、返事を送る。"""
        while True:
            if not self._requests:
                self._poll()                            # 要求がない → 受信を進める
                continue
            conn, req_id, body = self._requests.popleft()
            try:
                reply = self._handler(body)             # µBench の処理（中で call() してもよい）
                ok = len(reply) <= MAX_PAYLOAD          # 大きすぎる返事は送れないので「失敗」にする
            except Exception:
                ok = False                              # 処理が失敗した
            with self._c_lock:
                if ok:
                    self.lib.nb__rpc_respond(conn, req_id, reply, len(reply))
                else:
                    self.lib.nb__rpc_respond_error(conn, req_id, RPC_APP_ERROR)

    def serve(self, conn, handler):
        """（前の版との互換用）start_serving して、そのまま待ち続ける。conn は使わない。"""
        self.start_serving(handler)
        threading.Event().wait()
