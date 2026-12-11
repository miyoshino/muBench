"""
NetBlocks（libnb.so）を Python から使うためのwrapper。

µBench からは次の2つだけを使う想定:
  s0（呼ぶ側）: reply = nb.call(conn, b"request")
  s1（受ける側）: nb.serve(conn, handler)

ctypes の細かい設定（argtypes、in_dll、CFUNCTYPE）はこのファイルの中に閉じ込める。
"""
import ctypes
import threading
import time

READ_READY = 1  # nb_runtime.h の QUEUE_EVENT_READ_READY
MAX_MESSAGE = 1024  # 1回に受け取る最大バイト数
# 1回に送れる最大バイト数 = 1フレーム（linux_runtime.c の MAX_FRAME 1024）- ヘッダ（metadata.h の PP_HEADER_SIZE 22）
# これを超えると C 側が exit(1) でプロセスごと終了するので、送る前に Python で止める
MAX_PAYLOAD = 1024 - 22

# C のコールバックの型: void (*)(int event, nb__connection_t *conn)
CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)


class NetBlocks:
    def __init__(self, lib_path, interface, my_id):
        """libnb.so を読み込み、NetBlocks を初期化する。"""
        self.lib = ctypes.CDLL(lib_path)
        lib = self.lib

        # 引数・戻り値の型（ポインタを 64bit のまま渡すため）
        lib.nb__establish.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, CALLBACK]
        lib.nb__establish.restype = ctypes.c_void_p
        lib.nb__send.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.nb__read.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.nb__linux_runtime_init.argtypes = [ctypes.c_char_p]

        # 初期化: IF を開く → 自分の ID を設定 → プロトコルを初期化
        lib.nb__linux_runtime_init(interface.encode())
        ctypes.c_uint.in_dll(lib, "nb__my_host_id").value = my_id
        lib.nb__net_init()

        # C から呼ばれるコールバック。捨てられないよう self に持っておく
        self._callback = CALLBACK(self._on_event)

        # 受信したデータの置き場所
        # TODO: 受け取った bytes を入れておく変数を用意する（例: self.received = None）
        self.received = None  # 受信したデータを入れる変数

        # call を同時に1つだけにするための鍵（受け取り場所も C の送信バッファも1つしかないため）
        self._lock = threading.Lock()


    def _on_event(self, event, conn):
        """データが届いたときに C から呼ばれる。"""
        if event != READ_READY:
            return
        buf = ctypes.create_string_buffer(MAX_MESSAGE)
        n = self.lib.nb__read(conn, buf, MAX_MESSAGE)
        # TODO: buf.raw[:n] を、__init__ で用意した置き場所に保存する
        self.received = buf.raw[:n]  # 受信したデータを保存

    def poll(self):
        """受信処理を1回だけ進める（届いていれば _on_event が呼ばれる）。"""
        self.lib.nb__main_loop_step()

    def connect(self, peer_id, peer_app, my_app):
        """相手との接続を作って返す。"""
        return self.lib.nb__establish(peer_id, peer_app, my_app, self._callback)

    def call(self, conn, data, timeout=10):
        """data を送り、返事の bytes を返す。timeout 秒以内に届かなければ None。（s0 用）
        data が MAX_PAYLOAD を超えるときは送らずに ValueError を出す。"""
        if len(data) > MAX_PAYLOAD:
            raise ValueError(f"message too large: {len(data)} > {MAX_PAYLOAD} bytes")
        # 送ってから返事を受け取るまでを1組として、他のスレッドと重ならないようにする
        # （with を抜けるとき、return でも例外でも鍵は必ず外れる）
        with self._lock:
            self.received = None                    # 1. 前回の返事を消す
            self.lib.nb__send(conn, data, len(data))  # 2. 送る
            deadline = time.time() + timeout
            while self.received is None:            # 3. 返事が届くまで受信を進める
                if time.time() > deadline:
                    return None                     #    時間切れ
                self.poll()
            return self.received                    # 4. 届いた返事を返す

    def serve(self, conn, handler):
        """届いた要求を handler(bytes) で処理し、戻り値を送り返す。ずっと繰り返す。（s1 用）"""
        while True:
            self.poll()                         # 受信を進める
            if self.received is None:
                continue                        # まだ何も届いていない
            request = self.received
            self.received = None                # 次の要求のために空にする
            reply = handler(request)            # µBench の処理（今は任意の関数）
            if len(reply) > MAX_PAYLOAD:
                reply = b"0"                    # 大きすぎる返事は送れないので「失敗」を返す
            self.lib.nb__send(conn, reply, len(reply))  # 返事を送る
